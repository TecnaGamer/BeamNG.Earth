-- luajit mod/tests/test_icesheet.lua  (icesheet.lua through sea.lua: the ice sheets over frozen lake blocks, 'sea_ice')
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local S = dofile(dir .. '/stubs.lua')

local MODULE = 'beamngEarth/icesheet'
local realCreate = createObject
local failSheets, hiddenAt = 0, {}
createObject = function(class)
  local o = realCreate(class)
  function o:getId() return self.id end
  if class == 'TSStatic' then
    local reg = o.registerObject
    function o:registerObject(n)
      reg(self, n)
      if failSheets > 0 then failSheets = failSheets - 1; error('injected sheet failure') end
    end
  elseif class == 'WaterBlock' then
    local set = o.setRenderEnabled
    function o:setRenderEnabled(v)
      set(self, v)
      -- the water may only go under a sheet that is there
      if v == false and self.name and self.name:find('^bngEarthSea_L') then
        hiddenAt[#hiddenAt + 1] = scenetree.findObject('bngEarthIce_' .. self.name:sub(#'bngEarthSea_' + 1)) ~= nil
      end
    end
  end
  return o
end
getPlayerVehicle = function() return nil end
-- (the level's material, and a leftover of an unloaded copy)
local function material()
  local o = realCreate('Material'); o:registerObject('bngEarthIce'); return o
end
material()
local left = realCreate('TSStatic'); left:registerObject('bngEarthIce_Lold')
local other = realCreate('TSStatic'); other:registerObject('somebody_elses')

package.loaded['beamngEarth/sea'] = nil
local sea = require('beamngEarth/sea')
T.check(not scenetree.findObject('bngEarthIce_Lold'), 'a reload deletes the sheets left behind')
T.check(scenetree.findObject('somebody_elses') ~= nil, 'and no other static')
other:delete()

local far = { x = 9000, y = 9000, z = 50, vx = 0, vy = 0, vz = 0 }
local function tile(key, x, y, z, size, nx, ny) return { key, x, y, z, size, nx or 0, ny or 0 } end
local function seaMsg(a, tiles, shores) sea.onMessage({ type = 'sea', anchorId = a, tiles = tiles, shores = shores }) end
local function iceMsg(a, tiles, v) sea.onIce({ type = 'sea_ice', anchorId = a, v = v or 1, tiles = tiles }) end
local function run(a, n) for _ = 1, n or 6 do sea.update(a, far) end end
local function sheet(key) return scenetree.findObject('bngEarthIce_' .. key) end
local function water(key) return scenetree.findObject('bngEarthSea_' .. key) end
local function drawn(key) local w = water(key); return w ~= nil and w.renderEnabled ~= false end
local function sheets() return #S.liveOf('TSStatic') end
-- every block that is not drawn has its sheet, and every sheet its block
local function whole(what)
  for _, o in ipairs(S.liveOf('WaterBlock')) do
    if o.name ~= sea.PHYS_NAME and o.renderEnabled == false then
      T.check(sheet(o.name:sub(#sea.PREFIX + 1)) ~= nil, what .. ': no hole at ' .. o.name)
    end
  end
  for _, o in ipairs(S.liveOf('TSStatic')) do
    T.check(water(o.name:sub(#'bngEarthIce_' + 1)) ~= nil, what .. ': no sheet without its water: ' .. o.name)
  end
end

-- an old server, or nothing frozen: as before, nothing loaded
seaMsg(1, { tile('La', 0, 0, 5, 512), tile('Lb', 512, 0, 5, 256, .001, 0), tile('c', 2000, 0, 0, 512) })
run(1)
T.check(package.loaded[MODULE] == nil, 'no sea_ice: the module is not loaded')
iceMsg(1, {})
iceMsg(1, { { 'La', 200, 210, 220 } }, 2)
sea.onIce({ type = 'sea_ice', anchorId = 1, v = 1 })
iceMsg(1, { { 'La', 'x', 210, 220 }, 7 })
run(1)
T.check(package.loaded[MODULE] == nil and sheets() == 0, 'an empty, an unknown version, a broken message: nothing')
T.check(S.calls.setRenderEnabled == nil and sea.status().ice == nil, 'and no block touched')

-- frozen: the sheet first, the water hidden after it
iceMsg(1, { { 'La', 255, 0, 188 }, { 'Lnot', 1, 2, 3 } })
T.check(sheets() == 0, 'the message itself makes nothing')
sea.update(1, far)
T.check(sheet('La') and drawn('La'), 'first frame: the sheet, the water still drawn')
sea.update(1, far)
T.check(sheet('La') and not drawn('La'), 'next frame: the water hidden')
run(1)
local ice = package.loaded[MODULE]
local o = sheet('La')
T.check(sheets() == 1 and drawn('Lb') and drawn('c'), 'only the tile named')
T.near(o.pos.z, 5.05, 1e-9, '5 cm above the water')
T.check(o.scale.x == o.scale.y and o.scale.x == o.scale.z, 'the same scale on all axes (the normal stays upright)')
T.near(o.scale.x, 512 + ice.OVERLAP_M, 1e-9, 'the block\'s size')
T.check(o.fields.collisionType == 'None' and o.fields.decalType == 'None' and o.fields.castShadows == 'false'
  and o.fields.dynamic == 'true', 'no collision, no decals, no shadow')
T.check(o.canSave == false and o.useInstanceRenderData == true, 'never saved, its own colour')
T.check(o.fieldsAtRegister.shapeName == ice.SHAPE, 'its shape')
local r, g, b = o.fields.instanceColor:match('^(%S+) (%S+) (%S+) 1$')
T.near(tonumber(r), 1, 1e-4, 'red linear'); T.near(tonumber(g), 0, 1e-4, 'green linear')
T.near(tonumber(b), 0.50289, 1e-3, 'blue linear')
T.check((S.calls.reloadCollision or 0) == 0, 'no collision rebuild')

-- settled: nothing per frame
do
  local realPairs, scans, was = pairs, 0, S.calls.setRenderEnabled
  pairs = function(t) scans = scans + 1; return realPairs(t) end
  sea.update(1, far)
  pairs = realPairs
  T.check(scans <= 2 and S.calls.setRenderEnabled == was, 'settled: no scan for the ice: ' .. scans)
  local step, n = ice.step, 0
  ice.step = function(...) n = n + 1; return step(...) end
  run(1)
  ice.step = step
  T.check(n == 0, 'settled: the ice is not asked: ' .. n)
end

-- another colour: the same object
iceMsg(1, { { 'La', 0, 0, 0 }, { 'Lb', 9, 9, 9 } })
run(1)
T.check(sheet('La') == o and o.fields.instanceColor:find('^0.00000 0.00000 0.00000'), 'a new colour on the same sheet')
T.check(sheet('Lb') and sheet('Lb').fields.rotation == water('Lb').fields.rotation and sheet('Lb').fields.rotation,
  'a tilted tile\'s sheet tilts with it')

-- thaw: the water before the sheet goes
do
  local del, shown = o.delete, nil
  o.delete = function(self) shown = drawn('La'); del(self) end
  iceMsg(1, {})
  run(1)
  T.check(shown == true, 'thaw: the water drawn again before its sheet is deleted')
  T.check(sheets() == 0 and drawn('La') and drawn('Lb'), 'thaw: all open')
end

-- a few a frame
do
  local tiles, rows = {}, {}
  for i = 1, 30 do tiles[i] = tile('L' .. i, i * 64, 0, 3, 64); rows[i] = { 'L' .. i, 200, 200, 200 } end
  seaMsg(1, tiles); run(1, 20)
  iceMsg(1, rows)
  local last, most = 0, 0
  for _ = 1, 8 do
    sea.update(1, far); most = math.max(most, sheets() - last); last = sheets(); whole('filling')
  end
  T.check(last == 30 and most <= ice.PER_FRAME, 'at most 8 a frame: ' .. most .. ', all: ' .. last)
  iceMsg(1, {}); most = 0
  for _ = 1, 8 do
    sea.update(1, far); most = math.max(most, last - sheets()); last = sheets(); whole('thawing')
  end
  T.check(last == 0 and most <= ice.PER_FRAME, 'thaw: at most 8 a frame: ' .. most)
end

-- the tiles change: a gone one's sheet goes with it, a moved level's sheet follows, a new one with a row gets its own
seaMsg(1, { tile('La', 0, 0, 5, 512), tile('Lb', 512, 0, 5, 256) })
iceMsg(1, { { 'La', 200, 200, 200 }, { 'Lb', 200, 200, 200 }, { 'Ld', 200, 200, 200 } })
run(1)
seaMsg(1, { tile('La', 0, 0, 4, 512), tile('Ld', 1024, 0, 4, 256) })
whole('replaced, same frame')
run(1)
T.check(sheets() == 2 and not sheet('Lb') and sheet('Ld') and not drawn('Ld'), 'the sheets follow the set')
T.near(sheet('La').pos.z, 4.05, 1e-9, 'and its level')
whole('replaced')

-- a rebase of the origin: the sheets move with their water, the next set drops the old frame's rows
do
  local n = S.calls.createObject_TSStatic
  local shift = { apply = function(_, x, y, z) return x + 100, y, z + 1 end }
  sea.transform(shift, 2); run(2)
  T.check(S.calls.createObject_TSStatic == n and sheets() == 2, 'rebase: the same sheets')
  T.check(sheet('La').pos.x == 100 and math.abs(sheet('La').pos.z - 5.05) < 1e-9, 'rebase: moved')
  T.check(not drawn('La'), 'rebase: the water stays hidden')
  iceMsg(1, { { 'Ld', 1, 1, 1 } }); run(2)
  T.check(sheet('La') ~= nil, 'rebase: a late message of the old frame changes nothing')
  seaMsg(2, { tile('La', 700, 0, 5, 512) }); run(2)
  T.check(sheets() == 0 and drawn('La'), 'the new frame\'s set: an old key says nothing about it')
  iceMsg(2, { { 'La', 200, 200, 200 } }); run(2)
  T.check(sheets() == 1 and not drawn('La'), 'until its own ice comes')
end

-- ice before its set, kept for it
iceMsg(3, { { 'Lz', 200, 200, 200 } }); run(2)
T.check(sheet('La') and not sheet('Lz'), 'another anchor\'s ice waits')
seaMsg(3, { tile('Lz', 0, 0, 5, 512) }); run(3)
T.check(sheet('Lz') and sheets() == 1 and not drawn('Lz'), 'and is taken with its set')

-- a teleport (another anchor before its set came), a disconnect, a new connection, the level's end
run(4)
T.check(sheets() == 0 and #S.liveOf('WaterBlock') == 0, 'another anchor: water and sheets gone together')
run(3)
T.check(sheet('Lz') and not drawn('Lz'), 'and back')
sea.forgetIce(); run(3)
T.check(sheets() == 0 and drawn('Lz'), 'a new connection: open water until its ice comes')
iceMsg(3, { { 'Lz', 200, 200, 200 } }); run(3)
sea.clear()
T.check(sheets() == 0 and #S.liveOf('WaterBlock') == 0, 'disconnect: all gone at once')
seaMsg(3, { tile('Lz', 0, 0, 5, 512) }); run(3)
T.check(sheets() == 0 and drawn('Lz'), 'the next server starts with open water')
iceMsg(3, { { 'Lz', 200, 200, 200 } }); run(3)
for id, x in pairs(S.objects) do if x.class == 'TSStatic' or x.class == 'WaterBlock' then S.objects[id] = nil end end
sea.reset(); run(3)
T.check(sheets() == 0 and sea.status().tiles == 0, 'level end: nothing left, nothing made')

-- errors half way: open water, no half made sheet, tried a few times only, again with the next message
seaMsg(5, { tile('La', 0, 0, 5, 512) }); run(5)
failSheets = 1
iceMsg(5, { { 'La', 200, 200, 200 } })
sea.update(5, far)
T.check(sheets() == 0 and drawn('La'), 'a failed sheet: open water, nothing half made')
run(5)
T.check(sheet('La') and not drawn('La'), 'tried again')
iceMsg(5, {}); run(5)
failSheets = 1000
iceMsg(5, { { 'La', 200, 200, 200 } }); run(5, 20)
T.check(1000 - failSheets == ice.MAX_TRIES and drawn('La') and sheets() == 0, 'given up after ' .. (1000 - failSheets))
failSheets = 0
iceMsg(5, { { 'La', 200, 200, 200 } }); run(5)
T.check(sheet('La') and not drawn('La'), 'the next message tries again')
do      -- a sheet that fails while its block is hidden (a new colour), and a block whose hiding fails half way
  local o2 = sheet('La')
  o2.updateInstanceRenderData = function() error('injected colour failure') end
  iceMsg(5, { { 'La', 100, 100, 100 } })
  sea.update(5, far)
  T.check(drawn('La') and sheets() == 0, 'a failed colour: open water')
  run(5)
  T.check(sheet('La') and not drawn('La'), 'and a new sheet after it')
  iceMsg(5, {}); run(5)
  local w = water('La')
  local set, failed = w.setRenderEnabled, false
  function w:setRenderEnabled(v)
    set(self, v)
    if v == false and not failed then failed = true; error('injected hiding failure') end
  end
  iceMsg(5, { { 'La', 200, 200, 200 } }); sea.update(5, far); sea.update(5, far)
  T.check(failed and drawn('La') and sheets() == 0, 'a failed hiding: open water')
  run(5)
  T.check(sheet('La') and not drawn('La'), 'then hidden')
end
do      -- a sheet that will not go at first, when its block goes
  local s = sheet('La')
  local del = s.delete
  s.delete = function(self) self.delete = del; error('injected delete failure') end
  T.check(pcall(seaMsg, 5, {}), 'a failing sheet does not reach the sea message')
  T.check(water('La') == nil and s.delete == del, 'its water is gone at once')
  run(5)
  T.check(sheets() == 0 and water('La') == nil, 'and the next frame finishes it')
end

-- Codex N1-N5 and their like: a sheet's engine call fails once, three times or always; the water work is done all the same
-- o's method fails n times from now on (before it does anything); returns how often it was called since
local function failing(o, method, n)
  local real, calls = o[method], 0
  o[method] = function(self, ...)
    calls = calls + 1
    if calls <= n then error('injected ' .. method .. ' failure') end
    return real(self, ...)
  end
  return function() return calls end
end
local ROW = { 200, 200, 200 }
local function frozen(a, key, z, size)
  seaMsg(a, { tile(key, 0, 0, z or 5, size or 512) }); iceMsg(a, { { key, ROW[1], ROW[2], ROW[3] } }); run(a, 8)
  T.check(sheet(key) and not drawn(key), key .. ' frozen (test setup)')
  return sheet(key), water(key)
end
local shift = { apply = function(_, x, y, z) return x + 100, y, z + 1 end }
local function gone(id) return S.objects[id] == nil end
for _, n in ipairs({ 1, 3, 1e9 }) do
  local what = n == 1e9 and 'always: ' or n .. ' times: '
  -- N1: the rebase
  local s, w = frozen(20, 'La')
  failing(s, 'setPosition', n)
  T.check(pcall(sea.transform, shift, 21), what .. 'a sheet that cannot be moved does not stop the rebase')
  T.check(w.pos.x == 100 and w.pos.z == 6 and drawn('La') and gone(s.id), what .. 'its water moved and drawn')
  run(21, 6)
  T.check(sheet('La') and sheet('La').pos.x == 100 and not drawn('La'), what .. 'a new sheet at the new place')
  -- N1 and the sheet will not go either
  s, w = frozen(22, 'La')
  failing(s, 'setPosition', n); failing(s, 'delete', n)
  T.check(pcall(sea.transform, shift, 23), what .. 'nor one that cannot be deleted either')
  T.check(w.pos.x == 100 and drawn('La'), what .. 'its water moved and drawn')
  run(23, 40)
  if n < 1e9 then T.check(gone(s.id) and sheets() == 1 and not drawn('La'), what .. 'then replaced')
  else T.check(sheets() == 1 and drawn('La'), what .. 'no second sheet while the first is there'); S.objects[s.id] = nil end
  run(23, 300)
  T.check(sheets() == 1 and sheet('La') ~= s and not drawn('La'), what .. 'a new one once it is gone')

  -- N2: a tunnel under a frozen lake (16 m: not split, the key stays), and a new level under the same key
  local anchor = { geodeticToWorld = function(_, a, b2, c) return a, b2, c end }
  s, w = frozen(24, 'La', 5, 16)
  T.near(w.scale.z / 2, 100, 1e-9, 'deep before the tunnel (test setup)')
  failing(s, 'delete', n)
  T.check(pcall(sea.protect, 'n2', { { id = 'n2', r = 1, h = 4, nodes = { { -50, 0, -2 }, { 50, 0, -2 } } } }, anchor),
    what .. 'a sheet that will not go does not stop the tunnel')
  T.check(gone(w.id) and water('La') == nil, what .. 'the deep block goes at once')
  run(24, 2)
  T.check(water('La') and water('La').scale.z / 2 < 5, what .. 'the capped one comes')
  if n == 1e9 then run(24, 300); T.check(sheets() == 1 and drawn('La'), what .. 'never two sheets'); S.objects[s.id] = nil end
  run(24, 300)
  T.check(gone(s.id) and sheets() == 1 and not drawn('La'), what .. 'and is frozen again')
  sea.release('n2')
  s, w = frozen(25, 'La')
  failing(s, 'delete', n)
  T.check(pcall(seaMsg, 25, { tile('La', 0, 0, 3, 512) }), what .. 'nor a new level')
  run(25, 1)
  T.check(gone(w.id) and water('La').pos.z == 3, what .. 'the new level is there')
  S.objects[s.id] = nil; run(25, 300)
  T.check(sheet('La') and math.abs(sheet('La').pos.z - 3.05) < 1e-9, what .. 'and its ice')

  -- N3: the thaw, the sheet or the water's drawing failing
  for _, m in ipairs({ 'delete', 'setRenderEnabled' }) do
    s, w = frozen(26, 'La')
    local o3 = m == 'delete' and s or w
    local calls = failing(o3, m, n)
    iceMsg(26, {})
    T.check(pcall(run, 26, 40), what .. m .. ': the thaw does not throw')
    if n < 1e9 then
      T.check(sheets() == 0 and drawn('La'), what .. m .. ': thawed in the end')
    else
      T.check(m == 'setRenderEnabled' or drawn('La'), what .. m .. ': the water drawn')
      T.check(sheets() == 1, what .. m .. ': no hole in the lake: the sheet stays until the water is drawn')
      run(26, 3000)
      local c = calls()
      T.check(c > 15 and c < 40, what .. m .. ': never given up, seldom tried: ' .. c)
      T.check(sea.status().ice.owed == 1, what .. m .. ': counted')
      o3[m] = realCreate('x')[m]
      run(26, 300)
      T.check(sheets() == 0 and drawn('La'), what .. m .. ': done as soon as it can be')
    end
    local cleanup, asked = ice.cleanup, 0
    ice.cleanup = function() asked = asked + 1; return cleanup() end
    local step, steps = ice.step, 0
    ice.step = function(...) steps = steps + 1; return step(...) end
    run(26, 20)
    ice.cleanup, ice.step = cleanup, step
    T.check(asked == 0 and steps == 0, what .. m .. ': nothing a frame after it: ' .. asked .. ' ' .. steps)
    T.check(sea.status().ice.owed == 0, what .. m .. ': nothing owed')
  end

  -- disconnect, another anchor, the level's end: the water goes, the sheet when it can
  for _, how in ipairs({ 'clear', 'anchor' }) do
    s, w = frozen(27, 'La')
    failing(s, 'delete', n)
    T.check(pcall(how == 'clear' and sea.clear or function() sea.update(28, far) end), what .. how .. ' does not throw')
    T.check(#S.liveOf('WaterBlock') == 0, what .. how .. ': the water is gone')
    run(28, 40)
    if n < 1e9 then T.check(gone(s.id), what .. how .. ': the sheet too, without a set')
    else S.objects[s.id] = nil; run(28, 300) end
    T.check(sea.status().ice.owed == 0, what .. how .. ': nothing owed')
  end
  s, w = frozen(29, 'La')
  local calls = failing(s, 'delete', n)
  iceMsg(29, {}); run(29, 1)
  S.objects[s.id], S.objects[w.id] = nil, nil
  local c0 = calls()
  sea.reset()
  T.check(sea.status().ice.owed == 0, what .. 'the level\'s end: nothing owed')
  run(29, 300)
  T.check(calls() == c0 and sea.status().ice.owed == 0, what .. 'the level\'s end: its objects are not asked again')

  -- a reload: the sheet left behind will not go
  local l1, l2 = realCreate('TSStatic'), realCreate('WaterBlock')
  l1:registerObject('bngEarthIce_Lold'); l2:registerObject('bngEarthSea_Lold')
  failing(l1, 'delete', n)
  package.loaded['beamngEarth/sea'], package.loaded[MODULE] = nil, nil
  local okLoad, fresh = pcall(require, 'beamngEarth/sea')
  T.check(okLoad and gone(l2.id), what .. 'a reload: loaded, the old water gone')
  if okLoad then sea = fresh end
  for _ = 1, 40 do sea.update(30, far) end
  if n == 1e9 then S.objects[l1.id] = nil; for _ = 1, 300 do sea.update(30, far) end end
  T.check(gone(l1.id), what .. 'and the old sheet in the end')
  iceMsg(30, { { 'La', 1, 1, 1 } })
  ice = package.loaded[MODULE]
end
T.check(pcall(ice.step, nil) and pcall(ice.drop, 'L', nil), 'whatever goes wrong in it, the ice module does not throw')
do      -- the lookups themselves fail for the sheets only: the water's work and the physics block still come
  local s = frozen(31, 'La')
  local byId = scenetree.findObjectById
  scenetree.findObjectById = function(id) if id == s.id then error('injected lookup failure') end; return byId(id) end
  iceMsg(31, { { 'La', 1, 2, 3 } })
  T.check(pcall(sea.update, 31, { x = 0, y = 0, z = 4, vx = 0, vy = 0, vz = 0 }), 'a failing lookup does not stop the frame')
  T.check(scenetree.findObject(sea.PHYS_NAME) ~= nil, 'the physics block is made')
  T.check(pcall(sea.transform, shift, 32), 'nor the rebase')
  scenetree.findObjectById = byId
  run(32, 300)
  T.check(gone(s.id) and sheet('La') and not drawn('La'), 'frozen again after it')
end
do      -- N2's other half: the water's own delete fails in the replan: the old depth is not kept under its key
  seaMsg(33, { tile('La', 0, 0, 5, 512) }); run(33)
  local w = water('La')
  failing(w, 'delete', 1)
  pcall(seaMsg, 33, { tile('La', 0, 0, 2, 512) }); run(33)
  T.check(gone(w.id) and water('La') and water('La').pos.z == 2, 'a replan cut short is finished under the same key')
  run(33)
  local n = S.calls.createObject_WaterBlock
  run(33, 20)
  T.check(S.calls.createObject_WaterBlock == n, 'once')
end
do      -- N5: lakes only
  seaMsg(34, { tile('2048_0_0', 0, 0, 0, 512), tile('La', 512, 0, 5, 512) })
  iceMsg(34, { { '2048_0_0', 200, 200, 200 }, { 'La', 200, 200, 200 }, { 7, 1, 1, 1 } }); run(34)
  T.check(not sheet('2048_0_0') and drawn('2048_0_0') and sheet('La'), 'a row for the sea: the sea stays water, the lake freezes')
  iceMsg(34, { { 'Lx', 'x' } }); run(34)
  T.check(sheet('La') ~= nil, 'an unreadable message changes nothing')
  iceMsg(34, { { '2048_0_0', 200, 200, 200 } }); run(34)
  T.check(sheets() == 0 and drawn('La'), 'one that names no lake: no lake is frozen')
end

-- no shape, no material: the water as it is, nothing tried every frame
do
  local there = FS.fileExists
  FS.fileExists = function(_, p) return p ~= ice.SHAPE end
  seaMsg(5, { tile('La', 0, 0, 5, 512) }); iceMsg(5, { { 'La', 200, 200, 200 } }); run(5)
  T.check(sheets() == 0 and drawn('La'), 'no shape file: open water')
  FS.fileExists = there
  scenetree.findObject('bngEarthIce'):delete()
  iceMsg(5, { { 'La', 200, 200, 200 } }); run(5)
  T.check(sheets() == 0 and drawn('La') and (S.calls.loadJsonMaterialsFile or 0) > 0, 'no material: loaded, else open water')
  local n = S.calls.loadJsonMaterialsFile
  run(5)
  T.check(S.calls.loadJsonMaterialsFile == n, 'and not asked for every frame')
  seaMsg(5, { tile('La', 0, 0, 5, 512), tile('Lb', 512, 0, 5, 256) }); run(5)
  T.check(S.calls.loadJsonMaterialsFile == n, 'nor for each new tile')
  material()
  iceMsg(5, { { 'La', 200, 200, 200 } }); run(5)
  T.check(sheet('La') and not drawn('La'), 'with it: ice')
end

-- a tile split over a tunnel (waterguard): each piece with water has its sheet, the dry ones none
do
  local anchor = { geodeticToWorld = function(_, a, b2, c) return a, b2, c end }
  seaMsg(6, { tile('Lt', 0, 0, 5, 512) }); iceMsg(6, { { 'Lt', 200, 200, 200 } }); run(6)
  T.check(sheet('Lt') ~= nil, 'whole before the tunnel (test setup)')
  sea.protect('road', { { id = 'tun', r = 8, h = 4, nodes = { { -300, 10, 3 }, { 300, 10, 3 } } } }, anchor)
  whole('split, same frame')
  run(6, 90)
  local wet = 0
  for _, w in ipairs(S.liveOf('WaterBlock')) do
    if w.name ~= sea.PHYS_NAME then
      wet = wet + 1
      T.check(w.renderEnabled == false and sheet(w.name:sub(#sea.PREFIX + 1)), 'a piece\'s sheet: ' .. w.name)
    end
  end
  T.check(wet > 4 and sheets() == wet and not sheet('Lt'), 'one sheet a wet piece: ' .. sheets() .. ' of ' .. wet)
  sea.release('road'); run(6, 20)
  T.check(sheets() == 1 and sheet('Lt') and not drawn('Lt'), 'whole again without it')
end

-- the shore sound: silent beside ice, heard at open water and by the sea
do
  local function has() local s = sea.shores(); return (s.S1 and 'lake ' or '') .. (s.S2 and 'open ' or '') .. (s.S3 and 'sea' or '') end
  local shores = { { 'S1', 'lake', { { 0, 0, 5 }, { 50, 0, 5 }, { 100, 0, 5 } } },
    { 'S2', 'lake', { { 0, 0, 5 }, { 600, 0, 5 } } }, { 'S3', 'sea', { { 0, 0, 5 }, { 10, 0, 5 } } } }
  seaMsg(7, { tile('La', 0, 0, 5, 512), tile('Lb', 512, 0, 5, 512) }, shores); run(7)
  T.check(has() == 'lake open sea', 'open water: every shore: ' .. has())
  local ver = sea.riversVersion
  iceMsg(7, { { 'La', 200, 200, 200 } }); run(7)
  T.check(has() == 'open sea', 'beside ice: silent: ' .. has())
  T.check(sea.riversVersion ~= ver, 'and ambience.lua is told')
  ver = sea.riversVersion; run(7)
  T.check(sea.riversVersion == ver, 'once')
  iceMsg(7, {}); run(7)
  T.check(has() == 'lake open sea' and sea.riversVersion ~= ver, 'after the thaw: back')
end

-- walks of the list of what is owed (known by its records' wait) while f runs
local function walks(f)
  local realPairs, n = pairs, 0
  pairs = function(t)
    local _, v = next(t)
    if type(v) == 'table' and v.wait then n = n + 1 end
    return realPairs(t)
  end
  f()
  pairs = realPairs
  return n
end

-- Codex V1: what is owed and the ice's own work share one frame's budget, and what waits costs no walk through the list
do
  local tiles, rows, broken = {}, {}, false
  for i = 1, 16 do tiles[i] = tile('L' .. i, i * 64, 0, 3, 64); rows[i] = { 'L' .. i, 200, 200, 200 } end
  local function freeze()
    iceMsg(40, rows); run(40, 20)
    T.check(sheets() == 16, 'sixteen frozen (test setup): ' .. sheets())
    for _, s in ipairs(S.liveOf('TSStatic')) do
      local del = s.delete
      s.delete = function(self) if broken then error('injected delete failure') end; del(self) end
    end
  end
  local function thaw(what, frames)
    local last, most = sheets(), 0
    for _ = 1, frames do
      run(40, 1); most = math.max(most, last - sheets()); last = sheets(); whole(what)
    end
    T.check(last == 0 and most <= ice.PER_FRAME, what .. ': all gone, at most 8 a frame: ' .. most .. ', left ' .. last)
  end
  sea.clear(); run(40, 4)
  seaMsg(40, tiles); freeze()
  broken = true; iceMsg(40, {}); run(40, 1)
  T.check(sheets() == 16, 'the first frame\'s deletes fail (test setup)')
  broken = false; thaw('a thaw tried again', 6)
  freeze()
  broken = true; iceMsg(40, {}); run(40, 1000)
  local n = walks(function() run(40, 200) end)
  T.check(n <= 8, 'waiting costs no walk through the list: ' .. n .. ' in 200 frames')
  T.check(sea.status().ice.owed == 8 or sea.status().ice.owed == 16, 'still owed: ' .. sea.status().ice.owed)
  broken = false; run(40, 300)
  T.check(sheets() == 0 and sea.status().ice.owed == 0, 'and done as soon as it can be')
end

-- Codex V2: after a reload, a search for the old sheets that fails is owed like a sheet: tried until it succeeded
for _, how in ipairs({ { 'findClassObjects', 'TSStatic' }, { 'findObject', 'bngEarthIce_La' } }) do
  for _, n in ipairs({ how[1] == 'findObject' and 2 or 1, 1e9 }) do
    local fn, arg = how[1], how[2]
    local what = 'reload, ' .. fn .. (n == 1e9 and ' always: ' or ' ' .. n .. ' times: ')
    sea.clear()
    for _ = 1, 300 do sea.update(50, far) end
    T.check(sheets() == 0, what .. 'no sheet before (test setup)')
    local old = realCreate('TSStatic'); old:registerObject('bngEarthIce_La')
    local real, calls = scenetree[fn], 0
    scenetree[fn] = function(x)
      if x == arg then
        calls = calls + 1
        if calls <= n then error('injected ' .. fn .. ' failure') end
      end
      return real(x)
    end
    package.loaded['beamngEarth/sea'], package.loaded[MODULE] = nil, nil
    local okLoad, fresh = pcall(require, 'beamngEarth/sea')
    T.check(okLoad, what .. 'loaded')
    if okLoad then sea = fresh end
    seaMsg(50, { tile('La', 0, 0, 5, 512) }); iceMsg(50, { { 'La', 200, 200, 200 } })
    ice = package.loaded[MODULE]
    if n < 1e9 then
      run(50, 40)
    else
      run(50, 3000)
      T.check(calls > 15 and calls < 40, what .. 'never given up, seldom tried: ' .. calls)
      T.check(drawn('La') and sheets() == 1 and S.objects[old.id], what .. 'no second sheet beside the old one')
      local w = walks(function() run(50, 200) end)
      T.check(w <= 8, what .. 'waiting costs no walk through the list: ' .. w)
      T.check(sea.status().ice.owed == 1, what .. 'counted')
      scenetree[fn] = real
      run(50, 300)
    end
    scenetree[fn] = real
    T.check(S.objects[old.id] == nil, what .. 'the old sheet is deleted')
    T.check(sheets() == 1 and sheet('La') and not drawn('La'), what .. 'and the lake has its new one')
    T.check(sea.status().ice.owed == 0, what .. 'nothing owed')
    S.objects[old.id] = nil
  end
end

local bad = 0
for _, ok in ipairs(hiddenAt) do if not ok then bad = bad + 1 end end
T.check(#hiddenAt > 0 and bad == 0, 'water was only ever hidden under a sheet that is there: ' .. bad)
-- the material file has the material, and no object of ours has its name
local mj = io.open(dir .. '/../beamng_earth/levels/beamng_earth/art/weather/weather.materials.json'):read('*a')
T.check(mj:find('"' .. ice.MATERIAL .. '"', 1, true) and ice.PREFIX ~= ice.MATERIAL, 'the material is in the level\'s file')
local shape = io.open(dir .. '/../beamng_earth' .. ice.SHAPE, 'rb')
T.check(shape ~= nil, 'the shape is in the mod (tools/make_weather_assets.py --ice)')
if shape then
  T.check(shape:read('*a'):find('compression', 1, true) ~= nil, 'and is one')      -- (what is in it: test_seaice.py)
  shape:close()
end

T.done('test_icesheet')
