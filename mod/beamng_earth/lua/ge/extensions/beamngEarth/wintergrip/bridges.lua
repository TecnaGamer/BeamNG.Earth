-- Winter road details (wintergrip.lua): BeamNG.Earth's bridges, made to take decals.
-- Earth makes every mesh of its roads, the bridge decks too, with decalType 'None': a DecalRoad laid over objects
-- passes through them onto the ground below, so no rut or spot was ever seen on a bridge. Here the drawn bridge decks
-- (materials bne_bridge_*) within reach get a decalType that takes them, and what was laid there before the deck came
-- is laid again (the boxes find returns, decals.relay). Their collision-only copies beside the drawn mesh (collisionType
-- 'Collision Mesh') are left out: the decal would be drawn twice. Put back with restore.
local M = {}

M.GROUP = 'bngEarthRoads'            -- roads.lua's
M.TYPE = 'Visible Mesh Final'        -- (the mesh as drawn: what the game's own road editors give their meshes)
M.MATERIAL = '^bne_bridge_'
M.MATERIALS_MAX = 60                 -- (more: Earth's prewarm shape with every material, far under the world)

M.SKIN = { 'road', 'asphalt', 'deck' }   -- a road skin's materials (Earth's local road state lays its tile's road
                                     -- skin over the bridge deck too: bne_rs_local_road_asphalt_2lane, ...)
M.BOX_PAD_M = 1                      -- m: a deck's box this much wider when a road or a decal is over it
M.BOX_Z_M = 3                        -- m: ... and this much higher and lower

local kinds = {}                     -- object id -> 'deck' / 'skin' / false (by its materials, once)
local on = {}                        -- object id -> true: takes decals now
local boxes = {}                     -- the drawn decks' boxes { x0, y0, z0, x1, y1, z1 }
M.count = 0

-- Pure: a bridge's mesh, by its materials?
function M.isBridge(mats)
  if type(mats) ~= 'table' or #mats > M.MATERIALS_MAX then return false end
  for _, m in ipairs(mats) do
    if tostring(m):find(M.MATERIAL) then return true end
  end
  return false
end

-- Pure: 'deck' (a bridge's own mesh), 'skin' (a road's surface, drawn over a deck where one is under it) or false.
function M.kindOf(mats)
  if type(mats) ~= 'table' or #mats > M.MATERIALS_MAX then return false end
  if M.isBridge(mats) then return 'deck' end
  for _, m in ipairs(mats) do
    local n = tostring(m):lower()
    if not n:find('^bne_bld_') then
      for _, k in ipairs(M.SKIN) do if n:find(k, 1, true) then return 'skin' end end
    end
  end
  return false
end

-- Pure: do boxes a { x0, y0, z0, x1, y1, z1 } and b overlap, b grown by pad (and padZ up and down)?
function M.overlaps(a, b, pad, padZ)
  pad, padZ = pad or 0, padZ or 0
  return a[1] <= b[4] + pad and a[4] >= b[1] - pad and a[2] <= b[5] + pad and a[5] >= b[2] - pad
    and a[3] <= b[6] + padZ and a[6] >= b[3] - padZ
end

-- Pure: does the segment (ax, ay, az) - (bx, by, bz) pass through a deck's box (grown by BOX_PAD_M, BOX_Z_M)?
function M.segmentOn(list, ax, ay, az, bx, by, bz)
  local pad, pz = M.BOX_PAD_M, M.BOX_Z_M
  for _, b in ipairs(list or {}) do
    local t0, t1 = 0, 1
    local dx, dy = bx - ax, by - ay
    local okClip = true
    for _, e in ipairs({ { -dx, ax - (b[1] - pad) }, { dx, (b[4] + pad) - ax }, { -dy, ay - (b[2] - pad) },
        { dy, (b[5] + pad) - ay } }) do
      local pp, q = e[1], e[2]
      if pp == 0 then
        if q < 0 then okClip = false break end
      else
        local r = q / pp
        if pp < 0 then if r > t1 then okClip = false break elseif r > t0 then t0 = r end
        else if r < t0 then okClip = false break elseif r < t1 then t1 = r end end
      end
    end
    if okClip then
      local za, zb = az + (bz - az) * t0, az + (bz - az) * t1
      if math.max(za, zb) >= b[3] - pz and math.min(za, zb) <= b[6] + pz then return true end
    end
  end
  return false
end

-- The drawn decks' boxes now (find's last walk).
function M.boxes() return boxes end

local function earthGroup(st)
  if not (st and st.findObject and st.findObjectById) then return nil end
  local roads = package.loaded['beamngEarth/roads']
  return st.findObject(type(roads) == 'table' and roads.GROUP or M.GROUP)
end

local function boxOf(o)
  local b = o:getWorldBox()
  local z0, z1 = b.minExtents.z or 0, b.maxExtents.z or 0
  return { b.minExtents.x, b.minExtents.y, z0, b.maxExtents.x, b.maxExtents.y, z1 }
end

local function drawnOf(o) return not o:isHidden() and o:getField('collisionType', 0) ~= 'Collision Mesh' end

-- The bridge decks shown since the last call take decals now, and so does a road's skin drawn over one; one that
-- turned into a collision-only or hidden copy (Earth makes its meshes hidden and without collision first while it
-- swaps a tile), or a skin with no deck under it any more, no more.
-- -> the boxes { x0, y0, x1, y1 } of the decks whose decals are to be laid again (a new deck, or a new skin over one)
function M.find()
  local out = {}
  local st = rawget(_G, 'scenetree')
  local g = earthGroup(st)
  if not g then return out end
  local kinds2, on2, decks, skins, n = {}, {}, {}, {}, 0
  for i = 0, g:size() - 1 do
    local o = g:at(i)
    local id = o and o:getId()
    if id then
      local kind = kinds[id]
      if kind == nil then
        -- (a group hands out plain SimObjects: the TSStatic itself by its id)
        local ok, v = pcall(function()
          return o:getClassName() == 'TSStatic' and M.kindOf(st.findObjectById(id):getMaterialNames())
        end)
        kind = ok and v or false
      end
      kinds2[id] = kind
      o = kind and st.findObjectById(id) or nil
      if o and drawnOf(o) then
        if kind == 'deck' then decks[#decks + 1] = { id, boxOf(o) } else skins[#skins + 1] = { id, o } end
      end
    end
  end
  local list = {}
  for _, d in ipairs(decks) do list[#list + 1] = d[2] end
  local function want(id, o, yes)
    if yes then
      on2[id], n = true, n + 1
      if not on[id] then
        o:setField('decalType', 0, M.TYPE)
        return true
      end
    end
    return false
  end
  for _, d in ipairs(decks) do
    local id = d[1]
    if want(id, st.findObjectById(id), true) then out[#out + 1] = { d[2][1], d[2][2], d[2][4], d[2][5] } end
  end
  for _, sk in ipairs(skins) do
    local id, o = sk[1], sk[2]
    local sb, under = boxOf(o), nil
    for _, b in ipairs(list) do
      if M.overlaps(sb, b, M.BOX_PAD_M, M.BOX_Z_M) then
        under = under or {}
        under[#under + 1] = b
      end
    end
    if want(id, o, under ~= nil) then
      for _, b in ipairs(under) do out[#out + 1] = { b[1], b[2], b[4], b[5] } end
    end
  end
  for id in pairs(on) do                       -- (no more: hidden, a collision copy, no deck under it)
    if not on2[id] then
      local o = st.findObjectById(id)
      if o then pcall(function() o:setField('decalType', 0, 'None') end) end
    end
  end
  kinds, on, boxes, M.count = kinds2, on2, list, n      -- (objects that are gone: forgotten)
  return out
end

------------------------------------------------------------------------------------------------------------------------
-- Snow on the bridges: Earth snows its road decks (winterroad.lua: a packed snow layer over their asphalt, by the
-- street class's cover) but not its bridges (bne_bridge_asphalt, one layer of plain asphalt): a snowy street ran onto
-- a black bridge. Here that material gets the same second layer, the even packed snow of snowdeck.lua, at setSnow's
-- cover; 0: one layer again. Read back every call (a shape that loads later can bring a fresh copy of the material).
M.SNOW_MATERIAL = 'bne_bridge_asphalt'
M.SNOW_MAPS = {
  baseColorMap = '/art/beamngEarth/wintergrip/deck_snow_b.png',
  normalMap = '/assets/materials/baked_props/snow/snow_n.dds',
  roughnessMap = '/art/beamngEarth/wintergrip/deck_snow_r.png',
}
M.SNOW_STEP = 0.05
local snowSaved = nil          -- the material's own second layer and activeLayers before ours
local snowWritten = nil        -- the cover written (string)

-- Pure: the cover of a bridge's snow (0..1) for the road's look: Earth's deck cover of the street, at least the snow
-- or slush the ruts show there, a light one on a cleared road in a snowy land (Earth's photo of the road is white).
function M.snowCover(cover, rutLook)
  local c = tonumber(cover) or 0
  if rutLook == 'snow' then c = math.max(c, 0.8)
  elseif rutLook == 'slush' then c = math.max(c, 0.5)
  elseif rutLook == 'clear' then c = math.max(c, 0.3) end
  c = math.max(0, math.min(1, c))
  return math.floor(c / M.SNOW_STEP + 0.5) * M.SNOW_STEP
end

function M.setSnow(cover)
  local st = rawget(_G, 'scenetree')
  local mat = st and st.findObject and st.findObject(M.SNOW_MATERIAL)
  if not mat then snowWritten = nil return false end
  local want = string.format('%.2f', tonumber(cover) or 0)
  local ok, now = pcall(function() return mat:getField('baseColorMap', 1), mat:getField('opacityFactor', 1) end)
  local mine = ok and now == M.SNOW_MAPS.baseColorMap
  if want == snowWritten and (mine or want == '0.00') then return false end
  if want == '0.00' and not mine and not snowSaved then snowWritten = want return false end   -- (never ours)
  if not snowSaved then
    snowSaved = {}
    for _, k in ipairs({ 'baseColorMap', 'normalMap', 'roughnessMap', 'roughnessFactor', 'opacityFactor' }) do
      local okF, v = pcall(function() return mat:getField(k, 1) end)
      snowSaved[k] = okF and v or ''
    end
    if mine then                 -- (ours already, from before a reload of this mod: the engine's empty layer)
      snowSaved = { baseColorMap = '', normalMap = '', roughnessMap = '', roughnessFactor = '1', opacityFactor = '1' }
    end
    local okA, al = pcall(function() return mat:getField('activeLayers', 0) end)
    snowSaved.activeLayers = okA and al or '1'
  end
  pcall(function()
    if want ~= '0.00' then
      for k, v in pairs(M.SNOW_MAPS) do mat:setField(k, 1, v) end
      mat:setField('roughnessFactor', 1, '0.8')
      mat:setField('opacityFactor', 1, want)
      mat:setField('activeLayers', 0, '2')
    else
      for _, k in ipairs({ 'baseColorMap', 'normalMap', 'roughnessMap', 'roughnessFactor', 'opacityFactor' }) do
        mat:setField(k, 1, snowSaved[k] or '')
      end
      mat:setField('activeLayers', 0, snowSaved.activeLayers)
    end
    mat:flush(); mat:reload()
  end)
  snowWritten = want
  return true
end

-- Earth's own setting back.
function M.restore()
  local st = rawget(_G, 'scenetree')
  for id in pairs(on) do
    local o = st and st.findObjectById and st.findObjectById(id)
    if o then pcall(function() o:setField('decalType', 0, 'None') end) end
  end
  if snowWritten and snowWritten ~= '0.00' then pcall(M.setSnow, 0) end
  M.forget()
end

function M.forget() kinds, on, boxes, M.count, snowSaved, snowWritten = {}, {}, {}, 0, nil, nil end
function M.active() return next(on) ~= nil or (snowWritten ~= nil and snowWritten ~= '0.00') end

return M
