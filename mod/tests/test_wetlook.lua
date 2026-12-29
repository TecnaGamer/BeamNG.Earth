-- luajit mod/tests/test_wetlook.lua
-- beamngEarth/wetlook.lua (weather phase B): the material classes, the wetness steps and the own wetting / drying model,
-- the wet values; then the runtime against stub materials: a level change writes each material once, in batches, then
-- nothing per frame; drying puts the own values back (only where ours still hold); the wetter of W1's road state and the rain model.
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local S = dofile(dir .. '/stubs.lua')
local W = require('beamngEarth/wetlook')
local check, near = T.check, T.near

check(W.classOf('sidewalk_concrete') == 'concrete' and W.classOf('line_white') == 'marking', 'exact names')
check(W.classOf('bne_bld_roof_flat') == 'roof' and W.classOf('bne_bld_brick') == 'wall', 'roofs before walls')
check(W.classOf('bne_bld_skywin') == nil and W.classOf('bngEarthFar_v3') == nil and W.classOf(nil) == nil, 'not ours to wet')
check(W.classOf('Sidewalk_Tiles_02') == 'concrete' and W.classOf('road_kerb_glass') == nil and W.classOf('bngEarthGroundAsphalt') == nil,
  'words: other sets\' sidewalks; not glass, not our terrain layers')
check(W.classOf('AsphaltRoad_track_skidmarks') == nil and W.classOf('AsphaltRoad_track_tirewear') == nil
  and W.classOf('AsphaltRoad_variation_one_way') == 'asphalt',
  'the skid-mark decals never wetted (a 12 s freeze on the Deck at their first new value)')
check(W.levelOf(0) == 0 and W.levelOf(1) == W.LEVELS and W.levelOf(0.5) == 2, 'levels')
-- the own model: rain wets within minutes, the dry spell dries over DRY_S
local w = 0
for _ = 1, 30 do w = W.wetStep(w, 4, 60) end
check(w > 0.95, 'half an hour of 4 mm/h: soaked (' .. w .. ')')
local w2 = W.wetStep(0, 0.3, 600)
check(w2 > 0.2 and w2 < 0.6, 'drizzle: damp')
check(W.wetStep(1, 0, W.DRY_S / 2) == 0.5 and W.wetStep(0.1, 0, W.DRY_S) == 0, 'drying')
-- drying from the weather shown: a summer noon ~1 h, a clear calm night ~8 h, a cold overcast day ~17 h
local function hoursToDry(env) return W.HOLD_MM / W.evapMmH(env) end
local noon = hoursToDry({ tempC = 25, windMs = 3, deck = 0, sunElev = 60 })
local night = hoursToDry({ tempC = 5, windMs = 1, deck = 0, sunElev = -10 })
local grey = hoursToDry({ tempC = 2, windMs = 2, deck = 1, sunElev = 10 })
check(noon > 0.7 and noon < 1.3, string.format('summer noon: %.1f h', noon))
check(night > 5 and night < 11, string.format('clear night: %.1f h', night))
check(grey > 12 and grey < 26, string.format('cold overcast day: %.1f h', grey))
near(W.esat(0), 6.11, 0.01, 'Magnus at 0 degC')
check(W.wetStep(1, 0, 3600, { tempC = 25, windMs = 3, deck = 0, sunElev = 60 }) < 0.1, 'an hour of summer sun: dry')
local calls = 0
local wf = W.wetStep(1, 0, 3600, function() calls = calls + 1 return { tempC = 2, windMs = 2, deck = 1, sunElev = 10 } end)
check(wf > 0.9 and calls == 1, 'an hour of a cold grey day: still soaked, the weather read once')
W.wetStep(0, 0, 60, function() calls = calls + 1 return {} end)
check(calls == 1, 'dry: the weather not read')
-- the wet values: darker by porosity, glossier by gloss
local col, ro = W.wetValues('asphalt', { 0.5, 0.5, 0.5, 1 }, 0.8, W.LEVELS)
near(tonumber(col:match('^(%S+)')), 0.5 * (1 - W.WET_DARK * W.CLASSES.asphalt[1]), 1e-4, 'soaked asphalt darker')
near(tonumber(ro), 0.8 * (1 - W.WET_ROUGH * 0.75), 1e-4, 'and glossier')
col, ro = W.wetValues('metal', { 0.5, 0.5, 0.5, 1 }, nil, W.LEVELS)
check(col == nil and tonumber(ro) < 1, 'metal: not darker, glossier')
check(W.wetFromCondition('wet') == 0.8 and W.wetFromCondition('dry') == 0 and W.wetFromCondition(nil) == nil, 'W1 conditions')

-- runtime
local mats = {}
for _, n in ipairs({ 'sidewalk_concrete', 'line_white', 'bne_bld_roof_flat', 'bngEarthFar_v3' }) do
  local m = S.newObject('Material')
  m:registerObject(n)
  m:setField('baseColorFactor', 0, '0.8 0.8 0.8 1')
  m:setField('roughnessFactor', 0, '0.9')
  mats[n] = m
end
check(W.update(5, 0, true) == false, 'dry: nothing to do')
W._setOwn(1)
W.update(W.CHECK_S, 4, true)          -- the level changes: the batch starts
for _ = 1, 5 do W.update(0.016, 4, true) end
check(W.level() == W.LEVELS, 'soaked: the top level')
check(mats.sidewalk_concrete.fields.baseColorFactor ~= '0.8 0.8 0.8 1' and tonumber(mats.line_white.fields.roughnessFactor) < 0.9,
  'our materials wet')
check(mats.bngEarthFar_v3.fields.baseColorFactor == '0.8 0.8 0.8 1', 'not the far imagery')
local reloads = S.calls.reload_Material or 0
for _ = 1, 50 do W.update(0.016, 4, true) end
check((S.calls.reload_Material or 0) == reloads, 'steady wet: no material writes per frame')
-- someone else changes a material meanwhile: theirs stays when we dry
mats.line_white:setField('roughnessFactor', 0, '0.4')
W.update(W.CHECK_S, 0, false)          -- the weather off: back to dry at once
for _ = 1, 5 do W.update(0.016, 0, false) end
check(W.level() == 0 and mats.sidewalk_concrete.fields.baseColorFactor == '0.8000 0.8000 0.8000 1.0000', 'dry: own colour back')
check(mats.line_white.fields.roughnessFactor == '0.4', 'someone else\'s value kept')
-- a teleport leaves the old place's rain behind (the user, 2026-11-27)
W.reset()
for _ = 1, 400 do W.update(W.CHECK_S, 8, true) end
for _ = 1, 50 do W.update(0.016, 8, true) end
check(W.wetness() > 0.5 and W.level() > 0, 'teleport: wet before')
W.onTeleport()
W.update(0.016, 0, true)
for _ = 1, 50 do W.update(0.016, 0, true) end
check(W.wetness() == 0 and W.level() == 0, 'teleport: a dry place is dry at once')
W.update(W.CHECK_S, 8, true)
check(W.wetness() > 0 and W.wetness() < 0.5, 'teleport: rain at the new place wets it again over minutes')
-- W1's road state wins over the rain
package.loaded['beamngEarth/winter'] = { _state = function() return { roads = { {}, {}, { 'wet' } } }, 2 end }
W.reset()
W.update(W.CHECK_S, 0, true)
check(W.source == 'road state' and W.level() == W.levelOf(0.8), 'W1 says wet: wet without rain')
-- ... but a dry real road under a storm shown (a preset; the 2026-11-26 playtest: 'wet lvl=0 own=0.97 src=road state'):
-- the wetter of the two
package.loaded['beamngEarth/winter'] = { _state = function() return { roads = { {}, {}, { 'dry' } } }, 2 end }
W.reset()
W._setOwn(0.97)
W.update(W.CHECK_S, 8, true)
check(W.source == 'rain' and W.level() == W.LEVELS, 'the real road dry, the storm shown: wet by the rain model ('
  .. W.debugLine() .. ')')
check(select(1, W.wetOf(true, 0.8, 0.2)) == 0.8 and select(2, W.wetOf(true, 0.8, 0.2)) == 'road state'
  and select(1, W.wetOf(true, nil, 0.3)) == 0.3 and select(1, W.wetOf(false, 1, 1)) == 0, 'wetOf: the wetter one; off: dry')
package.loaded['beamngEarth/winter'] = nil
-- W1's road wetness is shown gradually (Baltimore, 2026-11-28: the whole road switched between wet and dry): the class
-- under the car goes through winter.stableRow, one place's next state dries the look over DRY_S, a new place's is shown
-- at once
check(W.roadStep(0.8, 0, 60) == 0.8 - 60 / W.DRY_S and W.roadStep(0.1, 0, W.DRY_S) == 0
  and W.roadStep(0, 0.8, 1e6) > 0.79 and W.roadStep(0, 0.8, 2) < 0.1 and W.roadStep(0.5, 0.5, 60) == 0.5, 'roadStep')
do
  local cond, cls, placeN, asked = 'wet', 0, 1, {}
  package.loaded['beamngEarth/winter'] = {
    _state = function() return { roads = { { cond }, { cond }, { cond }, { 'wet' }, { 'wet' } } }, cls end,
    stableRow = function(list, c) asked[#asked + 1] = c; return list[5] end,
    place = function() return placeN end }
  local function settle()
    for _ = 1, 50 do W.update(0.016, 0, true) end
    W.update(W.CHECK_S, 0, true)
    for _ = 1, 50 do W.update(0.016, 0, true) end
  end
  W.reset()
  W.update(W.CHECK_S, 0, true)
  check(W.level() == W.levelOf(0.8) and #asked > 0, 'a first state: wet at once, through winter.stableRow')
  cls = 3
  settle()
  check(W.level() == W.levelOf(0.8), 'another street: the same wet road')
  package.loaded['beamngEarth/winter']._state = function() return { roads = { { 'dry' }, { 'dry' }, { 'dry' },
    { 'dry' }, { 'dry' } } }, cls end
  package.loaded['beamngEarth/winter'].stableRow = nil
  settle()
  check(W.level() == W.levelOf(0.8) and W.roadWetness() > 0.79 and W.roadWetness() < 0.8,
    'the next hour says dry: drying, not dry at once (' .. tostring(W.roadWetness()) .. ')')
  for _ = 1, math.ceil(W.DRY_S / W.CHECK_S) + 2 do W.update(W.CHECK_S, 0, true); for _ = 1, 20 do W.update(0.016, 0, true) end end
  check(W.level() == 0 and W.roadWetness() == 0, 'dry after DRY_S')
  package.loaded['beamngEarth/winter']._state = function() return { roads = { {}, {}, { 'wet' } } }, 2 end
  settle()
  check(W.level() == 0 and W.roadWetness() > 0, 'wet again: not at once')
  for _ = 1, 300 / W.CHECK_S do W.update(W.CHECK_S, 0, true); for _ = 1, 20 do W.update(0.016, 0, true) end end
  check(W.level() >= 2, 'wet again within minutes (' .. tostring(W.roadWetness()) .. ')')
  placeN = 2
  package.loaded['beamngEarth/winter']._state = function() return { roads = { {}, {}, { 'dry' } } }, 2 end
  settle()
  check(W.level() == 0 and W.roadWetness() == 0, 'a new place\'s state: its own at once')
  package.loaded['beamngEarth/winter'] = nil
  W.reset()
end

-- puddles: none below PUDDLE_MIN, then deeper steps lower the material's alpha threshold (the deep pools first);
-- shown and hidden through roads.setPuddles at step changes only, never per frame
check(W.puddleStep(0) == 0 and W.puddleStep(W.PUDDLE_MIN - 0.01) == 0 and W.puddleStep(W.PUDDLE_MIN) == 1
  and W.puddleStep(1) == W.PUDDLE_STEPS, 'puddle steps')
check(W.puddleRef(0) == 255 and W.puddleRef(1) == W.PUDDLE_REF[1] and W.puddleRef(W.PUDDLE_STEPS) == W.PUDDLE_REF[2]
  and W.puddleRef(2) < W.puddleRef(1), 'thresholds fall as they fill')
do
  local pm = S.newObject('Material')
  pm:registerObject(W.PUDDLE_MAT)
  pm:setField('alphaRef', 0, '255')
  local shown, calls = nil, 0
  package.loaded['beamngEarth/roads'] = { setPuddles = function(on) shown = on; calls = calls + 1 end }
  W.reset()
  check(shown == false, 'a level start: the puddles made hidden')
  W._setOwn(1)
  W.update(W.CHECK_S, 8, true)
  check(shown == true and pm.fields.alphaRef == tostring(W.PUDDLE_REF[2]), 'soaked: shown, the full extent')
  local c0 = calls
  for _ = 1, 30 do W.update(0.016, 8, true) end
  W.update(W.CHECK_S, 8, true)
  check(calls == c0, 'steady: no more calls')
  W._setOwn(0.5)
  W.update(W.CHECK_S, 0, true)
  check(shown == true and tonumber(pm.fields.alphaRef) > W.PUDDLE_REF[2], 'drying: smaller')
  for _ = 1, 10 do W.update(0.016, 0, true) end      -- (the drying's material batch)
  W._setOwn(0.1)
  W.update(W.CHECK_S, 0, true)
  check(shown == false and pm.fields.alphaRef == '255', 'dry: hidden')
  W._setOwn(1)
  W.update(W.CHECK_S, 8, true)
  W.restoreAll()
  check(shown == false, 'the weather off: hidden at once')
  package.loaded['beamngEarth/roads'] = nil
end

-- grip (the user, 2026-11-26: "grip should follow the weather shown in game"): the own wetness as dry / damp / wet,
-- with a margin either side of a change; handed to winter.lua at changes only, the wet look on or off
check(W.gripCond(0) == nil and W.gripCond(0.3) == 'damp' and W.gripCond(0.9) == 'wet', 'grip conditions')
check(W.gripCond(W.GRIP_DAMP + 0.01, nil) == nil and W.gripCond(W.GRIP_DAMP + 0.01, 'damp') == 'damp'
  and W.gripCond(W.GRIP_DAMP - 0.01, 'damp') == 'damp' and W.gripCond(W.GRIP_DAMP - 0.04, 'damp') == nil,
  'damp: a margin either side')
check(W.gripCond(W.GRIP_WET + 0.01, 'damp') == 'damp' and W.gripCond(W.GRIP_WET - 0.01, 'wet') == 'wet'
  and W.gripCond(W.GRIP_WET + 0.04, 'damp') == 'wet' and W.gripCond(W.GRIP_WET - 0.04, 'wet') == 'damp',
  'wet: a margin either side')
do
  local got = {}
  package.loaded['beamngEarth/winter'] = { setShown = function(c) got[#got + 1] = tostring(c) end }
  W.reset()
  check(#got == 0, 'dry at a reset: winter not called')
  W._setOwn(0.97)
  W.update(W.CHECK_S, 8, false, true)
  check(got[#got] == 'wet' and W.grip() == 'wet' and W.level() == 0, 'the storm shown, wet look off: wet grip, no look')
  local n = #got
  for _ = 1, 20 do W.update(W.CHECK_S, 8, false, true) end
  check(#got == n, 'steady: winter not called again')
  W._setOwn(0.3)
  W.update(W.CHECK_S, 0, false, true)
  check(got[#got] == 'damp', 'drying: damp')
  W.update(W.CHECK_S, 0, false, false)
  check(got[#got] == 'nil' and W.grip() == nil and W.wetness() == 0, 'the setting off: dry grip, no memory')
  W._setOwn(0.97)
  W.update(W.CHECK_S, 8, true, true)
  W.reset()
  check(got[#got] == 'nil', 'a level end: dry grip')
  check(W.puddleRefShown() == 255, 'no puddles shown: threshold 255')
  package.loaded['beamngEarth/winter'] = nil
end

-- the new puddle look (the puddle plan R1, setting weatherPuddleLook: M.v2): the wet state is wetstate.lua's, the puddle
-- material becomes dark water mirroring a sky cubemap, its steps one a check, the material's own values back when off
do
  local WS = require('beamngEarth/wetstate')
  local now = 1764200000
  WS.clock = function() return now end
  local pm = scenetree.findObject(W.PUDDLE_MAT)
  pm:setField('baseColorFactor', 0, '0.36 0.39 0.44 1')
  pm:setField('roughnessFactor', 0, '0.06')
  pm:setField('cubemap', 0, '')
  local li = S.newObject('LevelInfo')
  li:registerObject('theLevelInfo')
  li:setField('globalEnviromentMap', 0, 'BNG_Sky_01_cubemap')
  local cube = S.newObject('CubemapData')
  cube:registerObject('bne_wetsky_overcast_city')
  local shown = nil
  package.loaded['beamngEarth/roads'] = { setPuddles = function(on) shown = on end }
  local gripGot = {}
  package.loaded['beamngEarth/winter'] = { setShown = function(c) gripGot[#gripGot + 1] = tostring(c) end }
  W.reset()
  W.setV2(true)
  check(W.v2 and pm.fields.baseColorFactor == '0.36 0.39 0.44 1', 'on: nothing written before a check')
  local storm = { rainMmH = 15, code = 95, tempC = 17, cover = { low = 100, mid = 100 } }
  local calls = 0
  local function src() calls = calls + 1; return { msg = storm, src = 'preset', key = 'storm@1', tC = 17 } end
  W.update(W.CHECK_S, 15, true, true, src)
  check(calls == 1 and pm.fields.baseColorFactor == W.V2_LOOK.base and pm.fields.roughnessFactor == W.V2_LOOK.rough
    and pm.fields.cubemap == 'bne_wetsky_overcast_city', 'the storm: dark water mirroring the overcast sky ('
    .. tostring(pm.fields.cubemap) .. ')')
  check(shown == true and pm.fields.alphaRef == tostring(W.puddleRefV2(1)) and W.wetness() == WS.wTarget(15000) / 1000
    and W.grip() == 'wet', 'a preset starts soaked: grip wet, the puddles from the first step')
  for _ = 1, 30 do W.update(0.016, 15, true, true, src) end
  check(calls == 1, 'between checks: the weather not asked again')
  for _ = 1, 20 do W.update(W.CHECK_S, 15, true, true, src) end
  check(pm.fields.alphaRef == tostring(W.V2_REF[2]) and W.puddleRefShown() == W.V2_REF[2], 'a step a check: full')
  local writes = W.writes
  for _ = 1, 10 do W.update(W.CHECK_S, 15, true, true, src) end
  check(W.writes == writes, 'steady: no material writes')
  -- the weather turns dry and sunny: the steps fall one a check as the water goes, the cubemap follows the sky
  storm = { rainMmH = 0, code = 0, tempC = 20, cover = { low = 0, mid = 0 } }
  local clear = S.newObject('CubemapData')
  clear:registerObject('bne_wetsky_clear_city')
  now = now + 14 * 3600
  W.update(W.CHECK_S, 0, true, true, src)
  check(pm.fields.cubemap == 'bne_wetsky_clear_city' and tonumber(pm.fields.alphaRef) > W.V2_REF[2], 'drying in sun: the clear sky, smaller')
  check(li.fields.globalEnviromentMap == 'bne_wetsky_clear_city', 'the level\'s environment map: ours while wet')
  -- off: the material's own values back, the old steps
  W.setV2(false)
  check(pm.fields.baseColorFactor == '0.36 0.39 0.44 1' and pm.fields.roughnessFactor == '0.06' and pm.fields.cubemap == ''
    and tonumber(pm.fields.alphaRef) == W.puddleRef(math.min(W.PUDDLE_STEPS, 11)), 'off: the old look back')
  check(WS.state() == nil, 'off: no wet state kept')
  check(li.fields.globalEnviromentMap == 'BNG_Sky_01_cubemap', 'off: the level\'s own environment map back')
  -- frozen: no water drawn
  W.reset()
  W.setV2(true)
  storm = { rainMmH = 15, code = 95, tempC = 17 }
  package.loaded['beamngEarth/winter'] = { setShown = function() end,
    _state = function() return { roads = { {}, {}, { 'packed' } } }, 2 end }
  for _ = 1, 5 do W.update(W.CHECK_S, 15, true, true, src) end
  check(pm.fields.alphaRef == '255' or W.puddleRefShown() == 255, 'packed snow: no water steps')
  -- the wet look off, the grip on: the state runs for the grip, no puddles
  package.loaded['beamngEarth/winter'] = { setShown = function() end }
  W.reset()
  W.update(W.CHECK_S, 15, false, true, src)
  check(W.grip() == 'wet' and W.puddleRefShown() == 255, 'grip only: wet, no puddles')
  W.update(W.CHECK_S, 15, false, false, src)
  check(WS.state() == nil and W.wetness() == 0, 'both off: nothing kept')
  W.setV2(false)
  package.loaded['beamngEarth/roads'] = nil
  package.loaded['beamngEarth/winter'] = nil
end
-- Codex r279-round2 P2: the old look's puddles from the server's road wetness are drawn under a preset, but aquaplaning
-- (puddleRefGrip) takes only the water the grip may use: none of the server's rows while serverWet says no
do
  W.reset()
  W.setV2(false)
  local allow = false
  package.loaded['beamngEarth/winter'] = { setShown = function() end, serverWet = function() return allow end,
    _state = function() return { roads = { {}, {}, { 'wet' } } }, 2 end, place = function() return 1 end }
  for _ = 1, 3 do W.update(W.CHECK_S, 0, true, true) end
  check(W.puddleRefShown() < 255, 'clear preset, server rows wet: the old look still draws its puddles')
  check(W.puddleRefGrip() == 255, 'clear preset: no puddle water for aquaplaning')
  allow = true
  W.update(W.CHECK_S, 0, true, true)
  check(W.puddleRefGrip() == W.puddleRefShown() and W.puddleRefGrip() < 255, 'real rain shown: the same water for both')
  W.reset()
  check(W.puddleRefGrip() == 255, 'reset: none')
  package.loaded['beamngEarth/winter'] = nil
end
-- Codex on 17fb1d0e: a 5-25 km teleport (under winter.PLACE_M) from a wet road to a dry one. The origin's state is
-- dropped when the teleport starts (winter.onTeleport: neither the look nor the grip keeps it) and the destination's,
-- the first state after it, is a new place: shown at once, not dried from the origin's over DRY_S.
do
  package.loaded['beamngEarth/winter'] = nil
  local WM = require('beamngEarth/winter')
  WM.reset()
  W.reset()
  local function st(lat, cond)
    local r = { cond, 0, 5, cond, 0, 0, 1 }
    return { type = 'snowstate', v = 1, lat = lat, lon = -76.6, roads = { r, r, r, r, r }, bridges = { r, r, r, r, r },
      ground = { 0, 0, 0, 0, 0, 0, 0 } }
  end
  local function settle()
    for _ = 1, 3 do
      for _ = 1, 50 do W.update(0.016, 0, true) end
      W.update(W.CHECK_S, 0, true)
    end
    for _ = 1, 50 do W.update(0.016, 0, true) end
  end
  WM.onState(st(39.28, 'wet'))
  settle()
  check(W.level() == W.levelOf(0.8), 'the origin: wet')
  local p = WM.place()
  WM.onTeleport()
  W.onTeleport()
  check(select(1, WM._state()) == nil, 'a teleport: the origin\'s state dropped')
  settle()
  check(W.level() == 0 and W.roadWetness() == nil, 'while the destination\'s state is on its way: not the origin\'s wet road')
  WM.onState(st(39.39, 'dry'))         -- (12 km north)
  check(WM.place() == p + 1, 'the first state after a teleport: a new place')
  settle()
  check(W.level() == 0 and W.roadWetness() == 0, 'the dry destination: dry at once')
  WM.onTeleport()
  W.onTeleport()
  WM.onState(st(39.50, 'wet'))
  settle()
  check(W.level() == W.levelOf(0.8), 'a wet destination: wet at once')
  WM.onState(st(39.50, 'dry'))         -- (its next hour, no teleport: the same place, drying)
  check(WM.place() == p + 2, 'the next hour: the same place')
  settle()
  check(W.level() == W.levelOf(0.8), 'one place\'s next state: drying over minutes')
  WM.reset()
  package.loaded['beamngEarth/winter'] = nil
  W.reset()
end
-- The 2026-11-28 lag hunt: a step rewrites every wet-capable material (~600 in a city, 2-3.5 ms each with its reload,
-- L0): at most BATCH a frame, the streets first, a material already on the step's values not reloaded again, and no
-- back and forth at a boundary in showers.
do
  check(W.BATCH == 1, 'one material a frame')
  check(W.levelStep(0.40, 1) == 1 and W.levelStep(0.42, 1) == 2 and W.levelStep(0.34, 2) == 2
    and W.levelStep(0.32, 2) == 1 and W.levelStep(0, 3) == 0 and W.levelStep(0.9, 1) == 4 and W.levelStep(0.5, nil) == 2,
    'levelStep: LEVEL_HYST past a boundary; dry is dry')
  W.reset()
  local many = {}
  for i = 1, 30 do
    local nm = (i % 3 == 0) and string.format('bne_bld_brick_%02d', i) or string.format('sidewalk_x%02d', i)
    local m = S.newObject('Material')
    m:registerObject(nm)
    m:setField('baseColorFactor', 0, '0.8 0.8 0.8 1')
    m:setField('roughnessFactor', 0, '0.9')
    many[nm] = m
  end
  W._setOwn(0.5)
  local perFrame, firstWall, firstWalk, frame = 0, nil, nil, 0
  W.update(W.CHECK_S, 0, true)
  for _ = 1, 80 do
    frame = frame + 1
    local r0 = S.calls.reload_Material or 0
    W._setOwn(0.5)
    W.update(0.016, 0, true)
    local d = (S.calls.reload_Material or 0) - r0
    perFrame = math.max(perFrame, d)
    for nm, m in pairs(many) do
      if m.fields.baseColorFactor ~= '0.8 0.8 0.8 1' then
        if nm:find('^bne_bld') then firstWall = firstWall or frame else firstWalk = firstWalk or frame end
      end
    end
  end
  check(W.level() == 2 and perFrame == W.BATCH, 'a step: at most BATCH reloads a frame (' .. perFrame .. ')')
  check(firstWalk and firstWall and firstWalk < firstWall, 'the streets\' materials first')
  for _, m in pairs(many) do check(m.fields.baseColorFactor ~= '0.8 0.8 0.8 1', 'every material wet in the end') break end
  -- the same step again (a restarted queue): nothing reloaded
  local r0 = S.calls.reload_Material or 0
  W.update(W.CHECK_S, 0, true)
  for _ = 1, 80 do W._setOwn(0.5); W.update(0.016, 0, true) end
  check((S.calls.reload_Material or 0) == r0, 'on its step already: no reload')
  -- showers: the wetness hovering at a boundary does not rewrite the materials back and forth
  W._setOwn(0.61)
  W.update(W.CHECK_S, 0, true)         -- (the puddles' step follows the wetness: its one write before counting)
  local writes = W.writes
  for i = 1, 40 do
    W._setOwn((i % 2 == 0) and 0.61 or 0.64)
    W.update(W.CHECK_S, 0, true)
    for _ = 1, 3 do W.update(0.016, 0, true) end
  end
  check(W.writes == writes and W.level() == 2, 'at a boundary: no rewrite (' .. (W.writes - writes) .. ')')
  for nm, m in pairs(many) do m:delete(); many[nm] = nil end
  W.reset()
end
-- The first rain with an empty shader cache (tq 757: 1.6-1.8 s in one frame on the Steam Deck, the puddle material's
-- shaders built when a view first drew it): the puddles must have been drawn before it, in the view of the moment, with
-- the look's own cubemap on and not one texel of the real atlas passing the game's alpha test; bounded, tried again
-- where no puddle was near, nothing more once both views are done.
do
  -- the atlas as the game samples it (tools/make_puddle_atlas.py: every mip's texels by value, after the BC4 round trip)
  local fh = assert(io.open(dir .. '/fixtures/puddle_atlas.json', 'r'))
  local atlas = dofile(dir .. '/minijson.lua').decode(fh:read('*a'))
  fh:close()
  fh = assert(io.open(dir .. '/../beamng_earth/levels/beamng_earth/art/shapes/beamngEarth/puddles.materials.json', 'r'))
  local def = dofile(dir .. '/minijson.lua').decode(fh:read('*a'))[W.PUDDLE_MAT]
  fh:close()
  local src = assert(io.open(dir .. '/../texture_sources/' .. atlas.source, 'rb'))
  local bytes = src:read('*a')
  src:close()
  local bit = require('bit')
  local crc = -1
  for i = 1, #bytes do
    crc = bit.bxor(crc, bytes:byte(i))
    for _ = 1, 8 do crc = bit.bxor(bit.rshift(crc, 1), bit.band(0xEDB88320, -bit.band(crc, 1))) end
  end
  check(#bytes == atlas.bytes and bit.bnot(crc) % 2 ^ 32 == atlas.crc32,
    'the atlas changed: tools/make_puddle_atlas.py --values-only')
  -- (permutations.h.hlsl processVisibility: clip(material.opacity - alphaTestValue) keeps 0 and up; defaultMat.hlsl
  -- processLayers: opacity = the layer's opacity factor x the opacity map)
  local function texels(ref, factor)
    local n = 0
    for _, level in ipairs(atlas.levels) do
      for v = 0, 255 do if factor * v / 255 - ref / 255 >= 0 then n = n + level[v + 1] end end
    end
    return n
  end
  check(texels(255, 1) > 5000, 'the threshold 255 alone does not hide the atlas (' .. texels(255, 1) .. ' texels)')
  check(texels(def.alphaRef, def.Stages[1].opacityFactor or 1) == 0, 'the material\'s own definition: unseen as well')
  local d1 = def.Stages[1]
  check(W.V1_LOOK and W.V1_LOOK.base == table.concat(d1.baseColorFactor, ' ') and tonumber(W.V1_LOOK.rough) == d1.roughnessFactor
    and tonumber(W.V1_LOOK.metal) == d1.metallicFactor and d1.cubemap == nil, 'the old look: the definition\'s own fields')
  fh = assert(io.open(dir .. '/../beamng_earth/levels/beamng_earth/main/MissionGroup/Sky/items.level.json', 'r'))
  check(fh:read('*a'):match('"globalEnviromentMap":"([^"]*)"') == W.LEVEL_ENV, 'and the level\'s own environment map')
  fh:close()
  local pm = scenetree.findObject(W.PUDDLE_MAT)
  -- (the engine can put a material back to its definition when a shape loads later: winterroad.lua's check)
  local function engineReset(factor)
    pm:setField('alphaRef', 0, tostring(def.alphaRef))
    pm:setField('opacityFactor', 0, tostring(factor or def.Stages[1].opacityFactor or 1))
    pm:setField('baseColorFactor', 0, table.concat(def.Stages[1].baseColorFactor, ' '))
    pm:setField('roughnessFactor', 0, tostring(def.Stages[1].roughnessFactor))
    pm:setField('metallicFactor', 0, tostring(def.Stages[1].metallicFactor))
    pm:setField('cubemap', 0, '')
  end
  local function lookOn()
    return pm.fields.baseColorFactor == (W.v2 and W.V2_LOOK.base or '0.36 0.39 0.44 1')
      and ((pm.fields.cubemap or '') ~= '') == W.v2
  end
  local function drawnNow() return texels(tonumber(pm.fields.alphaRef), tonumber(pm.fields.opacityFactor) or 1) end
  if not scenetree.findObject('bne_wetsky_clear_city') then S.newObject('CubemapData'):registerObject('bne_wetsky_clear_city') end
  local cam, near757, loading, shown, calls, hides, looks = 'orbit', false, false, false, 0, 0, 0
  local shownS, seen, frames = 0, 0, {}     -- s drawn while dry; the most texels passing; frames drawn per view
  local ambience, ambWas = require('beamngEarth/ambience'), nil
  ambWas, ambience.cabinCam = ambience.cabinCam, function() return cam == 'cabin' end
  local camWas = rawget(_G, 'core_camera')
  core_camera = { getPosition = function() return vec3(5, 6, 7) end, getForward = function() return vec3(0, 1, 0) end }
  local askedBehind = {}
  package.loaded['beamngEarth/roads'] = {
    puddleAhead = function(p, d, r, behind)
      looks = looks + 1
      askedBehind[cam] = behind == true
      return near757 and p.x == 5 and d.y == 1 and r > 0
    end,
    setPuddles = function(on) shown = on; calls = calls + 1; if not on then hides = hides + 1 end end }
  package.loaded['beamngEarth/loadprogress'] = { active = function() return loading end }
  local function storm() return { msg = { rainMmH = 15, code = 95, tempC = 17, cover = { low = 100 } }, src = 'preset', key = 'storm@757', tC = 17 } end
  local function frame(dt, rain, on)
    W.update(dt, rain or 0, on ~= false, false, W.v2 and (rain or 0) > 0 and storm or nil)
    if shown then
      frames[cam], shownS = (frames[cam] or 0) + 1, shownS + dt
      if (rain or 0) == 0 then seen = math.max(seen, drawnNow()) end
    end
  end
  local function run(seconds, rain, on) for _ = 1, seconds * 10 do frame(0.1, rain, on) end end
  local function untilShown(seconds) for _ = 1, seconds * 10 do if shown then return end; frame(0.1) end end
  local function fresh()
    W.reset()
    W._setOwn(0)
    engineReset(1)       -- (the engine's own default factor: the warm-up must not count on the definition's)
    cam, near757, loading, shown, calls, looks, shownS, seen, frames = 'orbit', true, false, false, 0, 0, 0, 0, {}
  end
  local S2 = W.CHECK_S + 0.2
  for _, v2 in ipairs({ true, false }) do
    W.setV2(v2)
    fresh()
    near757, loading = false, true
    run(6)
    check(calls == 0, 'no puddle near yet: nothing drawn')
    near757 = true
    run(20)
    check(shown and (frames.orbit or 0) > 50, 'loading: the puddles drawn')
    check(seen == 0, 'and not one texel of the atlas passes (' .. seen .. ')')
    check(lookOn(), 'the new look: drawn with its own cubemap (its shaders); the old one: without')
    loading = false
    run(2 * S2)
    check(not shown and not W.active(), 'loaded: hidden again, nothing left')
    cam = 'cabin'
    run(S2)
    check(shown and seen == 0, 'the first look from the seat: drawn there too, unseen')
    run(10 * S2)
    check(not shown and calls == 4 and (frames.cabin or 0) > 50, 'hidden again')
    check(askedBehind.cabin and not askedBehind.orbit, 'from the seat: puddles behind too (the mirrors)')
    local writes, looked = W.writes, looks
    for _ = 1, 3 do cam = 'orbit'; run(20); cam = 'cabin'; run(20) end
    check(calls == 4 and W.writes == writes and looks == looked and not W.active(), 'dry and steady, any view: nothing more')
    -- the rain after it: every step's puddles as the atlas gives them at the factor 1
    W._setOwn(1)
    for _ = 1, 12 do
      frame(W.CHECK_S, 20)
      if shown then
        check(drawnNow() == texels(W.puddleRefShown(), 1) and drawnNow() > 5000, 'rain: the real puddles in full')
      end
    end
    check(shown and tonumber(pm.fields.alphaRef) < 255, 'the rain shows them')

    -- one long freeze is one look, not the whole warm-up
    fresh()
    run(S2)
    check(shown, 'drawn')
    for _ = 1, W.WARM_N + 2 do frame(12) end
    check(shown, '12 s frames: still drawn, however many')
    run(2 * S2)
    check(shown, 'and for some steady looks after it')
    run(6 * S2)
    check(not shown, 'then done')

    -- a load that drags on: bounded
    fresh()
    loading = true
    run(600)
    check(not shown and shownS < 90, 'a 10 min load: drawn a bounded time (' .. shownS .. ' s)')
    loading = false
    local c0 = calls
    run(120)
    check(calls == c0, 'and done: the puddles were near')

    -- no puddle near, or gone before the view had them: not done, looked for again, ever less often
    fresh()
    near757 = false
    run(600)
    check(calls == 0 and looks > 3 and looks < 40, 'no puddle near for 10 min: not drawn, ' .. looks .. ' looks')
    near757 = true
    untilShown(W.WARM_RETRY_S + 3 * S2)
    check(shown and seen == 0, 'near at last: drawn')
    near757 = false
    run(600)
    check(not shown and shownS < 90, 'driven away: given up')
    near757 = true
    untilShown(W.WARM_RETRY_S + 3 * S2)
    check(shown, 'not done: tried again')
    run(10 * S2)
    c0 = calls
    run(200)
    check(not shown and calls == c0, 'and done')
    -- never settling (on slow frames, no look counts): all tries together bounded
    fresh()
    for _ = 1, 4000 do frame(5) end
    check(not shown and shownS / 5 < 200, 'no steady frame: given up (' .. shownS / 5 .. ' frames drawn)')

    -- a material whose factor the engine does not give, or does not keep: not drawn at all, better the stall
    fresh()
    pm.fields.opacityFactor = nil
    run(60)
    check(calls == 0, 'no opacity factor: no warm-up')
    fresh()
    local set = pm.setField
    pm.setField = function(o, k, i, v) if k ~= 'opacityFactor' then return set(o, k, i, v) end end
    run(60)
    check(calls == 0, 'a factor not kept: no warm-up')
    pm.setField = nil
    pm.setField = set
    -- a wet world left behind: made unseen before it is drawn
    fresh()
    pm:setField('alphaRef', 0, '15')
    run(S2)
    check(shown and seen == 0, 'a wet world before: unseen all the same')

    -- the engine puts the material back to its definition while the warm-up draws it (skins still loading): never seen,
    -- the look (its shaders) on again at the next check, and looked at from the start
    fresh()
    loading = true
    run(3)
    check(shown and lookOn(), 'loading: drawn')
    engineReset()
    run(S2)
    check(shown and seen == 0 and lookOn(), 'back at its definition: unseen all the same, the look on again')
    -- ... shortly before its end: looked at from the start
    fresh()
    run(W.WARM_N * S2)
    check(shown, 'nearly done')
    engineReset(1)
    run((W.WARM_N - 1) * S2)
    check(shown and drawnNow() == 0, 'put back meanwhile: looked at from the start')
    run(3 * S2)
    check(not shown, 'then done')
    fresh()
    loading = true
    run(S2)
    -- ... to values that would be seen: unseen again at the next check, once
    engineReset(1)
    run(S2)
    check(shown and drawnNow() == 0 and lookOn(), 'a visible state: unseen again at the next check')
    local w0 = W.writes
    run(5 * S2)
    check(shown and W.writes == w0, 'and nothing written after it')
    -- ... and an engine that does not take the factor any more: hidden, for good
    local setF = pm.setField
    engineReset(1)
    pm.setField = function(o, k, i, v) if k ~= 'opacityFactor' then return setF(o, k, i, v) end end
    run(S2)
    check(not shown and not W.active(), 'visible and not to be mended: hidden')
    c0, w0 = calls, W.writes
    run(200)
    pm.setField = nil
    pm.setField = setF
    check(calls == c0 and W.writes == w0, 'and not drawn again')

    -- the engine puts the material back while it rains: the real puddles again at the next check
    fresh()
    W._setOwn(1)
    for _ = 1, 15 do W._setOwn(1); frame(W.CHECK_S, 20) end
    local full = drawnNow()
    check(shown and full == texels(W.puddleRefShown(), 1) and full > 5000 and lookOn(), 'rain: the puddles in full')
    w0 = W.writes
    engineReset()
    W._setOwn(1)
    frame(W.CHECK_S, 20)
    check(shown and drawnNow() == full and lookOn() and W.writes == w0 + 1, 'back at its definition in the rain: mended, one write')
    for _ = 1, 10 do W._setOwn(1); frame(W.CHECK_S, 20) end
    check(W.writes == w0 + 1, 'steady rain: no more writes')
    -- ... where it does not keep what is written: tried again, ever less often, up to about a minute apart
    local function refuse(on)
      pm.setField = nil
      pm.setField = on and function(o, k, i, v) if k ~= 'opacityFactor' then return setF(o, k, i, v) end end or setF
    end
    local function soak(n)     -- n checks in steady full rain -> the checks at which something was written
      local at = {}
      for i = 1, n do
        local w1 = W.writes
        W._setOwn(1)
        frame(W.CHECK_S, 20)
        if W.writes > w1 then at[#at + 1] = i end
      end
      return at
    end
    engineReset()
    refuse(true)
    local at = soak(600 / W.CHECK_S)
    local widest = 0
    for i = 2, #at do
      widest = math.max(widest, at[i] - at[i - 1])
      check(at[i] - at[i - 1] >= math.max(2, i > 2 and at[i - 1] - at[i - 2] or 0), 'try ' .. i .. ': after no shorter a wait')
    end
    check(at[1] == 1 and #at >= 10 and #at <= 16 and widest * W.CHECK_S <= 70,
      'not kept for 10 min: ' .. #at .. ' tries, at most ' .. widest * W.CHECK_S .. ' s apart')
    -- ... a working one again (Codex, 2026-12-29: it stayed unseen for the rest of the rain): in full within that minute
    refuse(false)
    engineReset()
    at = soak(70 / W.CHECK_S)
    check(#at == 1 and drawnNow() == full and lookOn(), 'kept again: the puddles in full, by one write (' .. #at .. ')')
    engineReset()
    at = soak(5)
    check(#at == 1 and at[1] == 1 and drawnNow() == full, 'and a later reset is mended at the next check again')
    -- ... one that keeps it only until the next look: ever less often too
    at = {}
    for i = 1, 100 do
      engineReset()
      if #soak(1) > 0 then at[#at + 1] = i end
    end
    check(#at <= 10, 'put back at every look: ' .. #at .. ' writes in 100 looks')
    soak(70 / W.CHECK_S)
    -- ... and the look switched meanwhile: tried at the next check, whatever the wait had grown to
    engineReset()
    refuse(true)
    soak(100)
    W.setV2(not v2)
    refuse(false)
    engineReset()
    soak(1)
    check(drawnNow() > 5000 and lookOn(), 'the look switched while it was not kept: tried at once')
    W.setV2(v2)
    soak(20)
    check(drawnNow() == full and lookOn(), 'and back')
    -- ... and the look switched before the next check: the other look's real puddles at once
    engineReset()
    W.setV2(not v2)
    check(drawnNow() == texels(W.puddleRefShown(), 1) and drawnNow() > 5000, 'the look switched in the rain: real puddles at once')
    W.setV2(v2)
    -- the material loaded only after the rain's last step (the first skin made in the rain): from its definition to it
    fresh()
    local find, gone = scenetree.findObject, true
    scenetree.findObject = function(n) if gone and n == W.PUDDLE_MAT then return nil end return find(n) end
    for _ = 1, 15 do W._setOwn(1); frame(W.CHECK_S, 20) end
    gone = false
    engineReset()
    for _ = 1, 2 do W._setOwn(1); frame(W.CHECK_S, 20) end
    scenetree.findObject = find
    check(shown and drawnNow() == full and lookOn(), 'the material loaded late in the rain: the puddles in full')

    -- puddles near, but no material: looked for less often, as where no puddle is near; found when it comes
    fresh()
    gone = true
    scenetree.findObject = function(n) if gone and n == W.PUDDLE_MAT then return nil end return find(n) end
    run(600)
    check(calls == 0 and looks > 3 and looks < 40, 'no material for 10 min: ' .. looks .. ' looks')
    gone = false
    untilShown(W.WARM_RETRY_S + 3 * S2)
    scenetree.findObject = find
    check(shown and seen == 0, 'the material there at last: drawn')

    -- a reload of the extension with the scene left as it is (its state gone, the material as it was): the other look
    -- must not take the applied one for the material's own
    fresh()
    run(2 * S2)
    check(shown and lookOn(), 'drawn with the look')
    W.reset()
    run(2 * S2)
    W.setV2(not v2)
    run(2 * S2)
    check(lookOn(), 'reloaded while dry, then the other look: its own fields')
    -- ... and one that comes up with the other look
    W.setV2(true)
    fresh()
    local li = scenetree.findObject('theLevelInfo')
    li:setField('globalEnviromentMap', 0, W.LEVEL_ENV)
    for _ = 1, 15 do W._setOwn(1); frame(W.CHECK_S, 20) end
    check(li.fields.globalEnviromentMap == 'bne_wetsky_overcast_city', 'the storm\'s sky on the level')
    W.reset()
    W.v2 = v2
    for _ = 1, 15 do W._setOwn(1); frame(W.CHECK_S, 20) end
    check(lookOn() and drawnNow() == full, 'reloaded in the new look\'s rain: the look of the setting')
    W.setV2(false)
    check(lookOn() and (not v2 or li.fields.globalEnviromentMap == W.LEVEL_ENV), 'and off: the material\'s and the level\'s own')
    W.setV2(v2)

    -- rain while it is on: the puddles stay, never hidden and shown again
    fresh()
    run(3)
    check(shown and calls == 1, 'drawn before the rain')
    W._setOwn(1)
    hides = 0
    frame(W.CHECK_S, 10)
    run(20, 10)
    check(shown and drawnNow() > 5000 and hides == 0, 'the rain shows them, and they stay')
    -- the other look: ended, begun again
    fresh()
    run(3)
    W.setV2(not v2)
    check(not shown, 'the look changed: hidden, its shaders from the start')
    run(3)
    check(shown and seen == 0, 'and drawn again')
    W.setV2(v2)
    -- the wet look switched off meanwhile, or the weather
    fresh()
    run(3)
    check(shown, 'drawn')
    run(3, 0, false)
    check(not shown, 'the wet look off: hidden at once')
    run(3)
    W.restoreAll()
    check(not shown, 'the weather off: hidden')
  end
  ambience.cabinCam, core_camera = ambWas, camWas
  package.loaded['beamngEarth/roads'], package.loaded['beamngEarth/loadprogress'] = nil, nil
  W.setV2(false)
  W.reset()
end
check(W.puddleRefV2(0, 12) == 255 and W.puddleRefV2(1, 12) == W.V2_REF[1] and W.puddleRefV2(12, 12) == W.V2_REF[2],
  'new steps: thresholds')
check(W.skyCube({ rainMmH = 1 }, true) == 'bne_wetsky_overcast_city' and W.skyCube({ cover = { low = 10 } }, false)
  == 'bne_wetsky_clear_open', 'the sky mirrored')

T.done('test_wetlook')
