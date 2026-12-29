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
-- The first rain with an empty shader cache (tq 757: 1.6-1.8 s in one frame on the Steam Deck, the puddle material's shaders built when a
-- view first drew it): the puddles must have been drawn, invisible (threshold 255, the look's own cubemap on), in the
-- view of the moment before the rain shows them; nothing more once both views are done.
do
  local pm = scenetree.findObject(W.PUDDLE_MAT)
  pm:setField('alphaRef', 0, '255')
  if not scenetree.findObject('bne_wetsky_clear_city') then S.newObject('CubemapData'):registerObject('bne_wetsky_clear_city') end
  local cam, made, loading, shown, calls = 'orbit', false, false, false, 0
  local warmS = W.WARM_S or 8
  local drawn = {}          -- the views that drew the puddles, and the lowest threshold they were drawn at while dry
  local ambience, ambWas = require('beamngEarth/ambience'), nil
  ambWas, ambience.cabinCam = ambience.cabinCam, function() return cam == 'cabin' end
  package.loaded['beamngEarth/roads'] = { hasPuddles = function() return made end,
    setPuddles = function(on) shown = on; calls = calls + 1 end }
  package.loaded['beamngEarth/loadprogress'] = { active = function() return loading end }
  local function run(seconds, rain, on)
    for _ = 1, seconds * 10 do
      W.update(0.1, rain or 0, on ~= false, false)
      if shown then drawn[cam] = math.min(drawn[cam] or 255, tonumber(pm.fields.alphaRef)) end
    end
  end
  for _, v2 in ipairs({ true, false }) do
    W.reset()
    W.setV2(v2)
    cam, made, loading, drawn, calls = 'orbit', false, true, {}, 0
    run(6)
    check(calls == 0, 'no puddles in the world yet: nothing done')
    made = true
    run(warmS + 6)
    check(drawn.orbit == 255 and shown, 'loading: the puddles drawn, no pixel passing')
    check(not v2 or (pm.fields.cubemap or '') ~= '', 'the new look: drawn with its own cubemap (its shaders)')
    loading = false
    run(4)
    check(not shown and not W.active(), 'loaded: hidden again, nothing left')
    cam = 'cabin'
    run(4)
    check(drawn.cabin == 255 and shown, 'the first look from the seat: drawn there too')
    run(warmS)
    check(not shown and calls == 4, 'hidden again')
    local writes = W.writes
    for _ = 1, 3 do cam = 'orbit'; run(20); cam = 'cabin'; run(20) end
    check(calls == 4 and W.writes == writes and not W.active(), 'dry and steady, any view: nothing more')
    -- rain while it is on: the puddles stay, never hidden and shown again
    W.reset()
    cam, calls, shown = 'orbit', 0, false
    run(3)
    check(shown and calls == 1, 'drawn before the rain')
    W._setOwn(1)
    if v2 then
      W.setV2(false)              -- (the other look: ended, begun again)
      check(not shown, 'the look changed: hidden, its shaders from the start')
      calls, shown = 0, false
      W._setOwn(1)
    end
    W.update(W.CHECK_S, 10, true, false)
    run(warmS + 6, 10)
    check(shown and tonumber(pm.fields.alphaRef) < 255, 'the rain shows them, and they stay')
    -- the wet look switched off meanwhile, or the weather
    W.reset()
    W._setOwn(0)
    shown, calls = false, 0
    run(3)
    check(shown, 'drawn')
    run(3, 0, false)
    check(not shown, 'the wet look off: hidden at once')
    run(3)
    W.restoreAll()
    check(not shown, 'the weather off: hidden')
  end
  ambience.cabinCam = ambWas
  package.loaded['beamngEarth/roads'], package.loaded['beamngEarth/loadprogress'] = nil, nil
  W.setV2(false)
  W.reset()
end
check(W.puddleRefV2(0, 12) == 255 and W.puddleRefV2(1, 12) == W.V2_REF[1] and W.puddleRefV2(12, 12) == W.V2_REF[2],
  'new steps: thresholds')
check(W.skyCube({ rainMmH = 1 }, true) == 'bne_wetsky_overcast_city' and W.skyCube({ cover = { low = 10 } }, false)
  == 'bne_wetsky_clear_open', 'the sky mirrored')

T.done('test_wetlook')
