-- luajit mod/tests/test_roadstate.lua  (the local road state L1, roadstate.lua and winterroad.lua's level materials):
-- nothing loaded without a roadpatch; the level materials made once with fixed values (no writes); per tile the
-- instance colour eased toward its own wetness, at most WRITES_PER_FRAME object writes a frame, none while nothing
-- changes; new skin parts sharing the frame budget; the material flags one a frame; wetlook.lua leaves those classes' colour
-- to the tiles.
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local S = dofile(dir .. '/stubs.lua')

T.check(package.loaded['beamngEarth/roadstate'] == nil, 'off: not loaded by anything')

-- the level materials: 3 levels of each paint, deck and sidewalk, 3 bank colours; fixed values, darkened by instance
do
  local R = require('beamngEarth/winterroad')
  local mats = R.levelMaterials()
  local n = 0
  for name, m in pairs(mats) do
    n = n + 1
    T.check(m.name == name and m.Stages[1].instanceDiffuse == true, name .. ': named, instance-darkened')
  end
  T.check(n == 18, 'level materials: 9 paint, 3 decks, 3 sidewalks, 3 banks (' .. n .. ')')
  T.check(mats.bne_rs_line_white_k1.Stages[1].opacityFactor > mats.bne_rs_line_white_k2.Stages[1].opacityFactor
    and mats.bne_rs_line_white_k3.Stages[1].opacityFactor == 0, 'paint: less shown each level, none at 3')
  T.check(mats.bne_rs_deck_k3.Stages[2].opacityFactor == 1 and mats.bne_rs_walk_k1.Stages[2].opacityFactor < 0.34,
    'decks and sidewalks: the snow layer by level')
  T.check(mats.bne_rs_bank_d0 and mats.bne_rs_bank_d2 and mats.bne_rs_bank_d2.groundType == 'SNOW', 'banks by dirt')
  -- (the server's names)
  T.check(R.levelPaintName('crossing_white', 2) == 'bne_rs_crossing_white_k2' and R.levelDeckName(1) == 'bne_rs_deck_k1'
    and R.levelWalkName(3) == 'bne_rs_walk_k3' and R.levelBankName(0) == 'bne_rs_bank_d0', 'names as snowroad.py')
end

-- tiles: two skins with a road and a walk object each
local objs = {}
local function obj(name)
  local o = S.newObject('TSStatic')
  o:registerObject(name)
  return o
end
local tiles = { g17_1_1 = { road = obj('r1'), walk = obj('w1') }, g17_2_1 = { road = obj('r2'), walk = obj('w2') } }
for _, t in pairs(tiles) do objs[#objs + 1] = t.road; objs[#objs + 1] = t.walk end
local roadsStub = { refreshPartHook = function() end, skinObjects = function(k, whats)
  local t, out = tiles[k], {}
  if t then for _, w in ipairs(whats) do if t[w] then out[#out + 1] = t[w]:getID() end end end
  return out
end }
package.loaded['beamngEarth/roads'] = roadsStub
-- materials the flag pass finds
for _, n in ipairs({ 'sidewalk1', 'line_white', 'bne_bridge_concrete', 'bne_rs_walk_k1', 'bne_rs_deck_k1', 'bne_rs_line_white_k1', 'bne_bld_brick', 'tree_bark' }) do
  local m = S.newObject('Material'); m:registerObject(n)
end

_G.readFile = function() return nil end
_G.writeFile = function() return true end
_G.jsonEncode = function() return '{}' end
FS.directoryCreate = function() end
local W = require('beamngEarth/wetlook')
local wetOn = true
_G.beamngEarth_weather = { wetLookEnabled = function() return wetOn end }
local RS = require('beamngEarth/roadstate')
T.check(RS.update(0.016) == false, 'not active before a patch: nothing per frame')
T.check(not RS.needsFlag('sidewalk1') and RS.needsFlag('bne_rs_deck_k2') and not RS.needsFlag('bne_bld_brick')
  and not RS.needsFlag('tree_bark') and not RS.needsFlag('bne_bridge_concrete'), 'flags: the skins\' classes and the level materials')

-- Start with wetlook already owning a dark colour on a loaded sidewalk.
local tinted = scenetree.findObject('bne_bridge_concrete')
tinted:setField('baseColorFactor', 0, '0.8 0.8 0.8 1')
tinted:setField('roughnessFactor', 0, '0.9')
W._setOwn(1)
W.update(W.CHECK_S, 4, true, true)
for _ = 1, 20 do W.update(0.016, 4, true, true) end
T.check(tinted.fields.baseColorFactor ~= '0.8 0.8 0.8 1', 'scene had already tinted the material')
RS.onPatch({ type = 'roadpatch', v = 1, steps = 16, tiles = { g17_1_1 = 16, g17_2_1 = 0 } })
T.check(RS.isActive() and require('beamngEarth/winterroad').localMode == true and W.instanceClasses ~= nil
  and roadsStub.onSkinPart ~= nil, 'the first patch: on, the level materials\' mode, wetlook leaves the colour')
T.check(S.calls.loadJsonMaterialsFile ~= nil, 'the level materials loaded')

for _ = 1, 20 do W.update(0.016, 4, true, true) end
T.check(tonumber(tinted.fields.baseColorFactor:match('^%S+')) < 0.8 and tonumber(tinted.fields.roughnessFactor) < 0.9,
  'a garage made of bridge concrete keeps its global wet tint and roughness')
local create = createObject
function createObject(cls)
  local o = create(cls)
  function o:assignFieldsFromObject(src) for k,v in pairs(src.fields) do self.fields[k] = v end end
  function o:setFilename(f) self.filename = f end
  return o
end
function tinted:getFilename() return '/test/garage.materials.json' end
if RS.loadSkinMaterials then RS.loadSkinMaterials({'bne_bridge_concrete'}) end
local alias = scenetree.findObject('bne_rs_local_bne_bridge_concrete')
T.check(alias and tonumber(alias.fields.baseColorFactor:match('^%S+')) == 0.8 and alias.fields.instanceDiffuse == '1',
  'local mesh gets the dry base, independent of the garage')
createObject = create
-- the flags: one material a frame, never again
local r0 = S.calls.reload_Material or 0
RS.update(0.016)
T.check((S.calls.reload_Material or 0) - r0 == 1, 'one flag write a frame')
for _ = 1, 10 do RS.update(0.016) end
local r1 = S.calls.reload_Material or 0
T.check(r1 - r0 == 3, 'the three that need it flagged (' .. (r1 - r0) .. ')')
T.check(scenetree.findObject('bne_rs_walk_k1').fields.instanceDiffuse == '1' and tinted.fields.instanceDiffuse == nil
  and scenetree.findObject('bne_bld_brick').fields.instanceDiffuse == nil, 'the skins\' materials only')

-- the wet tile darkened at once (a first value), the dry one untouched; at most WRITES_PER_FRAME a frame
RS.update(RS.CHECK_S)
local u0 = S.calls.updateInstanceRenderData or 0
RS.update(0.016)
local wet = tiles.g17_1_1.road.fields.instanceColor
T.check(wet == RS.colorOf(16), 'the wet tile at its step (' .. tostring(wet) .. ')')
T.check(tiles.g17_2_1.road.fields.instanceColor == nil, 'the dry tile: no write')
T.check((S.calls.updateInstanceRenderData or 0) - u0 <= RS.WRITES_PER_FRAME, 'rate cap')
-- steady: nothing per frame
local u1 = S.calls.updateInstanceRenderData or 0
for _ = 1, 200 do RS.update(0.016) end
T.check((S.calls.updateInstanceRenderData or 0) == u1, 'steady: no writes')
-- the dry tile gets wet: eased over minutes, not at once (wetlook.roadStep), each step one write per object
RS.onPatch({ type = 'roadpatch', v = 1, steps = 16, tiles = { g17_1_1 = 16, g17_2_1 = 16 } })
for _ = 1, 60 do RS.update(RS.CHECK_S); RS.update(0.016) end
local s1 = tiles.g17_2_1.road.fields.instanceColor
T.check(s1 ~= nil and s1 ~= RS.colorOf(16), 'wetting: eased, not at once (' .. tostring(s1) .. ')')
for _ = 1, 1000 do RS.update(RS.CHECK_S); RS.update(0.016) end
T.check(tiles.g17_2_1.road.fields.instanceColor == RS.colorOf(16), 'wet within minutes')
-- the tiles are independent: one dries while the other stays wet
RS.onPatch({ type = 'roadpatch', v = 1, steps = 16, tiles = { g17_1_1 = 0, g17_2_1 = 16 } })
for _ = 1, 300 do RS.update(RS.CHECK_S); RS.update(0.016) end
T.check(tiles.g17_1_1.road.fields.instanceColor ~= RS.colorOf(16) and tiles.g17_2_1.road.fields.instanceColor
  == RS.colorOf(16), 'one tile drying, its neighbour wet: local')
-- A new skin part of the wet tile joins the update queue.
local nw = obj('w2b')
RS.onSkinPart({ gkey = 'g17_2_1' }, 'walk', nw:getID())
T.check(nw.fields.instanceColor == nil, 'callback queues its write')
tiles.g17_2_1.walk = nw
RS.update(0.016)
T.check(nw.fields.instanceColor == RS.colorOf(16), 'replacement receives the tile step in update')
RS.onSkinPart({ gkey = 'g17_2_1' }, 'bank', nw:getID())
-- wetlook: those classes' colour not written while the tiles have it
do
  local m = S.newObject('Material'); m:registerObject('bne_rs_local_sidewalk_concrete')
  m:setField('baseColorFactor', 0, '0.8 0.8 0.8 1'); m:setField('roughnessFactor', 0, '0.9')
  local b = S.newObject('Material'); b:registerObject('bne_bld_roof_flat')
  b:setField('baseColorFactor', 0, '0.8 0.8 0.8 1'); b:setField('roughnessFactor', 0, '0.9')
  W.reset()
  W._setOwn(1)
  W.update(W.CHECK_S, 4, true)
  for _ = 1, 200 do W.update(0.016, 4, true) end
  T.check(m.fields.baseColorFactor == '0.8 0.8 0.8 1' and tonumber(m.fields.roughnessFactor) < 0.9,
    'a skin class: gloss only, the colour is the tile\'s instance colour')
  T.check(b.fields.baseColorFactor ~= '0.8 0.8 0.8 1', 'roofs: as before (not per tile in L1)')
end
-- Wet grip may keep the rain integrator saturated while mesh visuals are disabled.
wetOn = false
W._setOwn(1)
RS.update(RS.CHECK_S)
RS.update(0.016)
T.check(tiles.g17_2_1.road.fields.instanceColor == RS.colorOf(0), 'Wet look off restores neutral with wet grip')
wetOn = true
-- A new same-name object needs its own successful flag, even at steady weather.
scenetree.findObject('bne_rs_walk_k1'):delete()
local replacement = S.newObject('Material')
replacement:registerObject('bne_rs_walk_k1')
local setField = replacement.setField
replacement.setField = function() error('still loading') end
RS.update(RS.RESCAN_S)
for i = 1, 20 do RS.update(0.016) end
T.check(replacement.fields.instanceDiffuse == nil, 'a transient material write failure')
replacement.setField = setField
RS.update(RS.RESCAN_S)
for i = 1, 20 do RS.update(0.016) end
T.check(replacement.fields.instanceDiffuse == '1', 'rescan repairs a replacement material')
-- winterroad in the local mode: no per-class writes
do
  local R = require('beamngEarth/winterroad')
  T.check(R.onState({ look = { marking = { 0, 0, 0, 0, 0 } } }) == 0, 'the local mode: the snowstate\'s look writes nothing')
end
-- the cap is per object: three wet tiles of two objects each take two frames (4, then 2)
do
  for _, k in ipairs({ 'g17_5_1', 'g17_6_1', 'g17_7_1' }) do tiles[k] = { road = obj(k .. 'r'), walk = obj(k .. 'w') } end
  RS.onTeleport()
  RS.onPatch({ type = 'roadpatch', v = 1, steps = 16, tiles = { g17_5_1 = 16, g17_6_1 = 16, g17_7_1 = 16 } })
  local per = {}
  local fresh = obj('callback-in-burst')
  for i = 1, 4 do
    local u = S.calls.updateInstanceRenderData or 0
    if i == 2 then RS.onSkinPart({ gkey = 'g17_6_1' }, 'walk', fresh:getID()) end
    RS.update(i == 1 and RS.CHECK_S or 0.016)       -- (the check, then frames)
    per[i] = (S.calls.updateInstanceRenderData or 0) - u
  end
  local sum = 0
  for _, n in ipairs(per) do sum = sum + n; T.check(n <= 4, 'frame cap includes callback and patch removal') end
  T.check(sum >= 7 and fresh.fields.instanceColor == RS.colorOf(16), 'all burst writes drain')
end
-- A callback burst alone used to evade the cap even with an empty tile queue.
local burst = {}
local w0 = RS.writes
for i = 1, 6 do
  burst[i] = obj('burst' .. i)
  RS.onSkinPart({ gkey = 'g17_7_1' }, 'walk', burst[i]:getID())
end
T.check(RS.writes == w0, 'callbacks never spend a separate frame budget')
RS.update(0.016)
T.check(RS.writes - w0 == 4, 'first four callback writes')
RS.update(0.016)
T.check(RS.writes - w0 == 6, 'remaining callback writes')
-- Disconnect while the level stays loaded. Cleanup is budgeted as well.
RS.reset(true)
T.check(not RS.isActive() and W.instanceClasses == nil and roadsStub.onSkinPart == nil
  and require('beamngEarth/winterroad').localMode == false, 'disconnect releases colour and winter ownership')
for _ = 1, 5 do
  local u = RS.writes
  RS.update(0.016)
  T.check(RS.writes - u <= 4, 'disconnect cleanup cap')
end
T.check(tiles.g17_7_1.road.fields.instanceColor == RS.colorOf(0), 'surviving instance restored on reconnect')
T.check(RS.update(0.016) == false, 'off server has no remaining updater work')
T.check(W.classOf('bne_rs_local_bne_bridge_concrete') == W.classOf('bne_bridge_concrete'),
  'after reconnect a surviving clone has its original wet-look class')

-- Record the actual object writes. A ten-tile burst must have one stable
-- prefix per frame, with no array shift for a dequeue.
do
  local patch, order = {}, {}
  for i = 10, 1, -1 do
    local k = string.format('g17_%02d_9', i)
    local o = obj(k)
    o.updateInstanceRenderData = function() order[#order+1] = k end
    tiles[k], patch[k] = {road=o}, 16
  end
  RS.onPatch({steps=16, tiles=patch})
  local remove, shifts = table.remove, 0
  table.remove = function(t, i)
    if i == 1 then shifts = shifts + 1 end
    return remove(t, i)
  end
  for frame = 1, 3 do
    RS.update(frame == 1 and RS.CHECK_S or 0)
    T.check(#order == math.min(frame*4, 10), 'FIFO frame ' .. frame)
  end
  table.remove = remove
  for i,k in ipairs(order) do T.check(k == string.format('g17_%02d_9', i), 'sorted FIFO write ' .. i) end
  T.check(shifts == 0, 'dequeues never shift the backlog')
end

T.done('test_roadstate')
