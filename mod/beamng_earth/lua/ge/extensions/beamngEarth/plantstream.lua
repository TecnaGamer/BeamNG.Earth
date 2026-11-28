-- Power plants in the world (the user, 2026-11-27: devo343's Earth Power Plants add-on built in, with the author's
-- permission; its layout, steam and lights are theirs, the plumbing ours). The server's plant geotiles (server
-- powerplants.py through earthd build_plants_geo: plants_tile / plants_drop, hello.plantGeo while the "Power plants"
-- setting is on) carry each plant within ~40 km: its plume sources (its mapped cooling towers and chimneys, else its
-- generic kit's), stand-ins for its mapped towers and chimneys, and the generic kit (earthfast pp_layout) of a plant
-- OpenStreetMap does not map at all. Here:
--   - the plume sources go to plumes.lua (one owner per geotile);
--   - the kit's shapes (the add-on's halls, boilers, towers... converted to DDS: tools/build_powerplant_kit.py) within
--     KIT_M, solid within SOLID_M (their collision through the mod's own rebuild, roads.markCollisionDirty, as the
--     pump jacks: never be:reloadCollision of our own);
--   - a mapped tower's / chimney's stand-in (the kit's tower / chimney shape scaled to it) between STAND_MIN_M (the
--     building tiles draw the real shell nearer: buildings.FAR_SEND_M) and STAND_M;
--   - red aviation lights at night on the kit's towers and chimneys (stock West Coast USA marker_light_red), blinking,
--     sized with distance as the add-on had them.
-- Nothing runs per frame while no plant is held (M.active()); with plants, one check every CHECK_S, creating at most
-- PER_CHECK objects.
local M = { PROTOCOL = 1 }
local geotile = require('beamngEarth/geotile')

M.KIT_DIR = '/levels/beamng_earth/art/shapes/beamngEarth/power_plants/kit/'
M.MATERIALS = M.KIT_DIR .. 'main.materials.json'
M.LIGHT_SHAPE = '/levels/west_coast_usa/art/shapes/objects/marker_light_red.dae'
M.LIGHT_SIZE_M = 18      -- the stock light's size (a cube of 18 m: scaled down to LIGHT_ANGLE x distance)
M.LIGHT_ANGLE = 0.0011   -- a light's size per metre of distance (the add-on's: ~4 px at 1080p at any distance)
M.LIGHT_MIN_M = 0.8
M.KIT_M = 12000
M.SOLID_M = 1500
M.STAND_MIN_M = 5000      -- (the skyline draws the real shells out to ~4.8 km: buildings.SKY_*)
M.STAND_M = 30000
M.LIGHT_M = 20000
M.CHECK_S = 0.5
M.PER_CHECK = 6
M.BLINK_S = 2.0          -- the lights' period (a multiple of 2 x CHECK_S): on for the first half
M.HYST_M = 300           -- each distance switch has this much slack (a road winding across one never flips it)
M.SHAPE_H = { tower = 150, stack = 200 }     -- the kit shapes' heights (the add-on's build_assets.py)
M.SHAPE_R = { tower = 57, stack = 9.5 }      -- ... and base radii
M.onCollide = nil        -- (core: roads.markCollisionDirty)
M.plumes = nil           -- (core: require('beamngEarth/plumes'); nil: no plumes)

local tiles = {}         -- geotile key -> { frame, pivot, rows (the server's), plants = { placed plant } }
local count = 0          -- plants held
local lastCheck = -1e9
local materialsLoaded = false
local moveObjects                 -- (below)
M.made = 0

local function finite(v) return type(v) == 'number' and v == v and v > -math.huge and v < math.huge end

local function owner(key) return 'plants:' .. tostring(key) end

local function deleteId(id)
  local o = id and scenetree.findObjectById(id)
  if o then o:delete() end
end

-- Pure: a plant row placed by pl (geotile.placement): the same row in game coordinates (positions mapped, yaws turned).
function M.placeRow(r, pl, yaw)
  local function at(x, y, z) return geotile.apply(pl, x, y, z) end
  local p = { id = r.id, name = r.name, fuel = r.fuel, mw = r.mw, closed = r.closed == true,
    sources = {}, solids = {}, lights = {}, stands = {} }
  p.x, p.y, p.z = at(r.x, r.y, r.z)
  for _, s in ipairs(r.sources or {}) do
    if finite(s.x) and finite(s.y) and finite(s.z) then
      local x, y, z = at(s.x, s.y, s.z)
      p.sources[#p.sources + 1] = { id = s.id, kind = s.kind, x = x, y = y, z = z, r = s.r, h = s.h, fuel = r.fuel,
        closed = p.closed }
    end
  end
  for _, s in ipairs(r.solids or {}) do
    if type(s.shape) == 'string' and s.shape:match('^[%w_]+$') and finite(s.x) and finite(s.y) and finite(s.z) then
      local x, y, z = at(s.x, s.y, s.z)
      p.solids[#p.solids + 1] = { shape = s.shape, x = x, y = y, z = z, yaw = (tonumber(s.yaw) or 0) + yaw,
        sx = tonumber(s.sx) or 1, sy = tonumber(s.sy) or 1, sz = tonumber(s.sz) or 1 }
    end
  end
  for _, l in ipairs(r.lights or {}) do
    if type(l) == 'table' and finite(l[1]) and finite(l[2]) and finite(l[3]) then
      local x, y, z = at(l[1], l[2], l[3])
      p.lights[#p.lights + 1] = { x = x, y = y, z = z }
    end
  end
  for _, s in ipairs(r.stands or {}) do
    if (s.kind == 'tower' or s.kind == 'stack') and finite(s.x) and finite(s.h) and finite(s.r) and s.h > 0 then
      local x, y, z = at(s.x, s.y, s.z)
      p.stands[#p.stands + 1] = { id = s.id, kind = s.kind, x = x, y = y, z = z, h = s.h, r = s.r }
      -- (a stand-in's aviation lights: its rim / its top)
      local top = z + s.h
      if s.kind == 'stack' then
        p.lights[#p.lights + 1] = { x = x, y = y, z = top + 2 }
      else
        for k = 0, 2 do
          local a = math.rad(k * 120 + 30)
          p.lights[#p.lights + 1] = { x = x + 0.67 * s.r * math.cos(a), y = y + 0.67 * s.r * math.sin(a), z = top + 2 }
        end
      end
    end
  end
  return p
end

-- Pure: the shape file of a kit piece ('tower' -> .../bne_pp_tower.dae; a closed plant's weathered '_old' look).
function M.shapeOf(shape, closed)
  local old = closed and shape ~= 'light' and '_old' or ''
  return M.KIT_DIR .. 'bne_pp_' .. shape .. old .. '.dae'
end

-- Pure: a stand-in as a kit piece (the kit's tower / chimney shape scaled to the mapped one's size).
function M.standPiece(s)
  local h0, r0 = M.SHAPE_H[s.kind], M.SHAPE_R[s.kind]
  local sxy = s.r / r0
  return { shape = s.kind, x = s.x, y = s.y, z = s.z, yaw = 0, sx = sxy, sy = sxy, sz = s.h / h0 }
end

-- (the kit's main.materials.json is the level's own: the engine loads it with the level, as europe_stops'; checked once)
local function ensureMaterials()
  if materialsLoaded then return true end
  materialsLoaded = not FS or FS:fileExists(M.MATERIALS)
  return materialsLoaded
end

local function makeStatic(shape, x, y, z, yaw, sx, sy, sz, collide)
  local o = createObject('TSStatic')
  o:setField('shapeName', 0, shape)
  o:setField('collisionType', 0, collide and 'Visible Mesh' or 'None')
  o:setField('decalType', 0, 'None')
  o:setField('dynamic', 0, 'false')
  o.canSave = false
  local h = math.rad(yaw or 0) / 2
  o:setScale(vec3(sx or 1, sy or 1, sz or 1))
  o:setPosRot(x, y, z, 0, 0, -math.sin(h), math.cos(h))
  o:registerObject('')
  if scenetree.MissionGroup then scenetree.MissionGroup:addObject(o) end
  M.made = M.made + 1
  return o:getID()
end

local function dropObjects(p)
  local had = false
  for _, list in ipairs({ p.solidIds or {}, p.standIds or {}, p.lightIds or {} }) do
    for _, id in pairs(list) do deleteId(id); had = true end
  end
  if had and p.solidOn and M.onCollide then M.onCollide(p.x, p.y) end
  p.solidIds, p.standIds, p.lightIds, p.solidOn = nil, nil, nil, nil
end

local function moveTo(id, x, y, z, yaw, sx, sy, sz)
  local o = id and scenetree.findObjectById(id)
  if not o then return end
  local h = math.rad(yaw or 0) / 2
  if sx then o:setScale(vec3(sx, sy, sz)) end
  o:setPosRot(x, y, z, 0, 0, -math.sin(h), math.cos(h))
end

-- A plant's objects placed at its (new) row's places (after a rebase).
moveObjects = function(p)
  for i, s in ipairs(p.solids) do moveTo(p.solidIds and p.solidIds[i], s.x, s.y, s.z, s.yaw) end
  for i, s in ipairs(p.stands) do
    local q = M.standPiece(s)
    moveTo(p.standIds and p.standIds[i], q.x, q.y, q.z, q.yaw)
  end
  for i, l in ipairs(p.lights) do moveTo(p.lightIds and p.lightIds[i], l.x, l.y, l.z, 0) end
end

local function plumeSources(t)
  local out = {}
  for _, p in ipairs(t.plants) do
    for _, s in ipairs(p.sources) do out[#out + 1] = s end
  end
  return out
end

local function place(key, t, anchor)
  if not anchor then return end
  local pl = geotile.placement(t.frame, anchor, 0, 0, t.pivot)
  local yaw = geotile.yawOf(pl)
  local old = {}
  for _, p in ipairs(t.plants or {}) do old[p.id] = p end
  t.plants = {}
  for _, r in ipairs(t.rows) do
    if type(r) == 'table' and finite(r.x) and finite(r.y) and finite(r.z) then
      local p = M.placeRow(r, pl, yaw)
      local o = old[p.id]
      if o then           -- (a rebase: its objects moved to the new places, not made again; the rows are the same)
        old[p.id] = nil
        p.solidIds, p.standIds, p.lightIds, p.solidOn, p.collideSaid = o.solidIds, o.standIds, o.lightIds, o.solidOn,
          o.collideSaid
        moveObjects(p)
        if p.solidOn and M.onCollide then M.onCollide(p.x, p.y) end   -- (a teleport's rebuild came before the move)
      end
      t.plants[#t.plants + 1] = p
    end
  end
  for _, o in pairs(old) do dropObjects(o) end
  if M.plumes then M.plumes.setSources(owner(key), plumeSources(t)) end
end

local function recount()
  count = 0
  for _, t in pairs(tiles) do count = count + #(t.plants or {}) end
end

function M.onTile(msg, anchor, sessionId)
  if type(msg) ~= 'table' or not geotile.isKey(msg.key) then return false end
  local ok, data = true, msg.data
  if type(data) ~= 'table' then
    if type(msg.path) ~= 'string' then return false end
    ok, data = pcall(function() return jsonDecode(readFile(msg.path) or '') end)
  end
  if not ok or type(data) ~= 'table' or type(data.plants) ~= 'table' then return false end
  if sessionId == nil or data.sid ~= sessionId then return false end
  local frame = geotile.frameOf({ key = msg.key, frame = msg.frame or data.frame })
  if not frame then return false end
  M.onDrop({ key = msg.key })
  local t = { frame = frame, pivot = tonumber(msg.pivot) or tonumber(data.pivot) or 0, rows = data.plants, plants = {} }
  tiles[msg.key] = t
  place(msg.key, t, anchor)
  recount()
  lastCheck = -1e9
  return true
end

function M.onDrop(msg)
  local t = type(msg) == 'table' and tiles[msg.key]
  if not t then return end
  for _, p in ipairs(t.plants or {}) do dropObjects(p) end
  if M.plumes then M.plumes.dropOwner(owner(msg.key)) end
  tiles[msg.key] = nil
  recount()
end

-- After a rebase (core: the new anchor): every plant placed again from its tile, its objects made again as needed.
function M.reanchor(anchor)
  for key, t in pairs(tiles) do place(key, t, anchor) end
  lastCheck = -1e9
end

function M.reset()
  for key in pairs(tiles) do M.onDrop({ key = key }) end
  tiles, count = {}, 0
end

function M.active() return count > 0 end

-- Pure: is the environment's time of day (0..1, 0 noon) night for the lights?
function M.isNight(tod)
  tod = tonumber(tod)
  return tod ~= nil and tod > 0.27 and tod < 0.73
end

local function nightNow()
  local env = rawget(_G, 'core_environment')
  local ok, t = pcall(function() return env and env.getTimeOfDay and env.getTimeOfDay() end)
  return ok and type(t) == 'table' and M.isNight(t.time)
end

-- Pure: whether a distance switch is on, with slack (on below lo, off above hi, else as it was).
function M.band(d, lo, hi, was)
  if was then return d <= hi end
  return d <= lo
end

local function syncPlant(p, cx, cy, budget, night, blinkOn)
  local d = math.sqrt((p.x - cx) ^ 2 + (p.y - cy) ^ 2)
  local H = M.HYST_M
  -- the kit
  local wantKit = #p.solids > 0 and M.band(d, M.KIT_M, M.KIT_M + H, p.solidIds ~= nil)
  if wantKit then
    if not p.solidIds then
      if budget[1] <= 0 then return end
      p.solidIds = {}
    end
    local collide = M.band(d, M.SOLID_M - H / 2, M.SOLID_M + H / 2, p.solidOn == true)
    if p.solidOn ~= nil and p.solidOn ~= collide then         -- (solid now / no longer: made again)
      for _, id in pairs(p.solidIds) do deleteId(id) end
      p.solidIds, p.collideSaid = {}, nil
      if M.onCollide then M.onCollide(p.x, p.y) end
    end
    p.solidOn = collide
    for i, s in ipairs(p.solids) do
      if not p.solidIds[i] then
        if budget[1] <= 0 then return end
        budget[1] = budget[1] - 1
        local ok, id = pcall(makeStatic, M.shapeOf(s.shape, p.closed), s.x, s.y, s.z, s.yaw, s.sx, s.sy, s.sz, collide)
        p.solidIds[i] = ok and id or false
      end
    end
    if collide and M.onCollide and not p.collideSaid then p.collideSaid = true; M.onCollide(p.x, p.y) end
  elseif p.solidIds then
    for _, id in pairs(p.solidIds) do deleteId(id) end
    if p.solidOn and M.onCollide then M.onCollide(p.x, p.y) end
    p.solidIds, p.solidOn, p.collideSaid = nil, nil, nil
  end
  -- stand-ins for its mapped towers and chimneys past the skyline, each by its own distance
  if #p.stands > 0 then
    p.standIds = p.standIds or {}
    for i, s in ipairs(p.stands) do
      local ds = math.sqrt((s.x - cx) ^ 2 + (s.y - cy) ^ 2)
      local has = p.standIds[i] ~= nil
      local want = M.band(-ds, -M.STAND_MIN_M - H, -M.STAND_MIN_M, has) and M.band(ds, M.STAND_M, M.STAND_M + H, has)
      if want and not has then
        if budget[1] <= 0 then return end
        budget[1] = budget[1] - 1
        local q = M.standPiece(s)
        local ok, id = pcall(makeStatic, M.shapeOf(q.shape, p.closed), q.x, q.y, q.z, q.yaw, q.sx, q.sy, q.sz, false)
        p.standIds[i] = ok and id or false
      elseif not want and has then
        deleteId(p.standIds[i])
        p.standIds[i] = nil
      end
    end
  end
  -- aviation lights (night only; blinking, sized with distance: set again only when 10 % off)
  local wantLights = night and #p.lights > 0 and d <= M.LIGHT_M
  if wantLights then
    p.lightIds = p.lightIds or {}
    p.lightSize = p.lightSize or {}
    for i, l in ipairs(p.lights) do
      local id = p.lightIds[i]
      local o = id and scenetree.findObjectById(id)
      local size = math.max(M.LIGHT_MIN_M, M.LIGHT_ANGLE * math.sqrt((l.x - cx) ^ 2 + (l.y - cy) ^ 2)) / M.LIGHT_SIZE_M
      if not o then
        if budget[1] <= 0 then return end
        budget[1] = budget[1] - 1
        local ok, nid = pcall(makeStatic, M.LIGHT_SHAPE, l.x, l.y, l.z, 0, size, size, size, false)
        p.lightIds[i] = ok and nid or false
        p.lightSize[i] = size
        o = ok and scenetree.findObjectById(nid) or nil
      elseif math.abs(size - (p.lightSize[i] or 0)) > 0.1 * size then
        o:setScale(vec3(size, size, size))
        p.lightSize[i] = size
      end
      if o and o.setHidden and p.lightOn ~= blinkOn then o:setHidden(not blinkOn) end
    end
    p.lightOn = blinkOn
  elseif p.lightIds then
    for _, id in pairs(p.lightIds) do deleteId(id) end
    p.lightIds, p.lightSize, p.lightOn = nil, nil, nil
  end
end

-- Per frame while M.active() (core): the objects round the camera kept up, every CHECK_S.
function M.update(now, cx, cy)
  if count == 0 or now - lastCheck < M.CHECK_S then return end
  lastCheck = now
  if not ensureMaterials() then return end
  local budget = { M.PER_CHECK }
  local night = nightNow()
  local blinkOn = (now % M.BLINK_S) < M.BLINK_S / 2
  for _, t in pairs(tiles) do
    for _, p in ipairs(t.plants) do syncPlant(p, cx, cy, budget, night, blinkOn) end
  end
end

-- The world map's / the console's view of what is held.
function M.status()
  local n, kit, stands, lights = 0, 0, 0, 0
  for _, t in pairs(tiles) do
    for _, p in ipairs(t.plants or {}) do
      n = n + 1
      for _ in pairs(p.solidIds or {}) do kit = kit + 1 end
      for _ in pairs(p.standIds or {}) do stands = stands + 1 end
      for _ in pairs(p.lightIds or {}) do lights = lights + 1 end
    end
  end
  return { plants = n, kitObjects = kit, standIns = stands, lights = lights, made = M.made }
end

-- The plants held nearest the camera (console: beamngEarth_core's plants()): { {name, fuel, mw, km}... }.
function M.nearest(cx, cy, n)
  local out = {}
  for _, t in pairs(tiles) do
    for _, p in ipairs(t.plants or {}) do
      out[#out + 1] = { name = p.name, fuel = p.fuel, mw = p.mw, closed = p.closed,
        km = math.sqrt((p.x - cx) ^ 2 + (p.y - cy) ^ 2) / 1000 }
    end
  end
  table.sort(out, function(a, b) return a.km < b.km end)
  for i = #out, (n or 10) + 1, -1 do out[i] = nil end
  return out
end

return M
