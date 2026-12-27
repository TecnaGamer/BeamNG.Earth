-- luajit mod/tests/test_propdistance.lua  (trees.lua setPropDistance: the small props' draw distance, settings
-- propDistance; tq383 stage 1, opt-in). 'normal' is the old code path (the caps table is the registry itself);
-- far / farther scale the classed groups' caps once, snapped to a ladder; the quick reject follows the new caps.
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
dofile(dir .. '/stubs.lua')

local items = {}
local realCreate = createObject
createObject = function(class)
  local o = realCreate(class)
  if class == 'Forest' then
    local mine, fdata = {}, {}
    function fdata:createNewItem(d, m, sc)
      local it = { d = d, sc = sc }; items[it] = true; mine[it] = true; return it
    end
    function fdata:removeItem(it) items[it] = nil; mine[it] = nil end
    function o:getData() return fdata end
    local del = o.delete
    function o:delete() for it in pairs(mine) do items[it] = nil end; if del then del(self) end end
  end
  return o
end
worldEditorCppApi = { createObject = function(class) return createObject(class) end }
Sim = { getDataBlockSet = function() return { addObject = function() end } end }
loadJsonMaterialsFile = function() end
MatrixF = function()
  return { setFromEuler = function(self, e) self.e = e end, setColumn = function(self, c, v) end,
           setPosition = function(self, p) self.p = p end }
end
local files = {}
readFile = function(p) return files[p] end
jsonDecode = function(s) return assert(load('return ' .. s))() end

local trees = require('beamngEarth/trees')
trees.PROP_LEAD_S, trees.NEAR_URGENT_MS, trees.POOL_SPARE_DRIVE, trees.NEW_SHAPES_PER_FRAME = 0, 0, 0, 1
trees.EVERY_N, trees.FRAME_MS, trees.POOL_SPARE = 1, math.huge, 0
local function count() local n = 0; for _ in pairs(items) do n = n + 1 end; return n end

-- the registry as loaded (before any test writes to it)
local base = {}
for g, c in pairs(trees.GROUP_MAX_M) do base[g] = c end
local function distinct(list)
  local seen, n = {}, 0
  for _, v in ipairs(list) do if not seen[v] then seen[v] = true; n = n + 1 end end
  return n, seen
end

-- normal (the default): nothing changes, the same table object, the original band function
T.check(trees.propDistance == 'normal', 'default: normal')
T.check(rawequal(trees.capsNow, trees.GROUP_MAX_M), 'normal: capsNow IS GROUP_MAX_M (the same object)')
T.check(trees.bandCapsFn() == trees._bandCapsBase, 'normal: the original band function')
T.check(trees.setPropDistance('normal') == false and rawequal(trees.capsNow, trees.GROUP_MAX_M),
  'normal again: unchanged, false')
local normalBands = trees.bandCapsNow()
local n0, seen0 = distinct(normalBands)

-- the data: every class names a group registered at load with a cap under 1000; the ladder sorted, of base caps
local classes = {}
for g, class in pairs(trees.PROP_CLASS) do
  local b = base[g] or trees.NZ_CAPS[g]     -- (New Zealand's shrub caps: registered with the first tile holding one)
  T.check(b ~= nil and b < 1000, 'PROP_CLASS ' .. g .. ': registered at load (or NZ_CAPS) under 1000 m (' .. tostring(b) .. ')')
  classes[class] = true
end
T.check(trees.PROP_CLASS.nz_shrub_north == 'shrub' and trees.PROP_CLASS.nz_shrub_south == 'shrub'
  and base.nz_shrub_north == nil and base.nz_shrub_south == nil, "NZ's shrubs: classed as shrubs, not capped at load")
for class in pairs(classes) do
  T.check(trees.PROP_SCALE.far[class] and trees.PROP_SCALE.farther[class], 'class ' .. class .. ': a factor at each level')
end
for _, g in ipairs({ 'rock', 'desert_rock', 'slope_rock', 'lampglow', 'cliff', 'guardrail' }) do
  T.check(trees.PROP_CLASS[g] == nil, g .. ': not scaled')
end
local ladderOK = true
for i, v in ipairs(trees.PROP_LADDER) do
  if (i > 1 and v <= trees.PROP_LADDER[i - 1]) or not seen0[v] then ladderOK = false end
end
T.check(ladderOK, 'the ladder: ascending, every step a cap already in use')

-- the pure snap
T.check(trees.propCap(120, 1.25) == 150 and trees.propCap(120, 1.5) == 150, 'door 120: 150 at 1.25 and 1.5')
T.check(trees.propCap(200, 1.25) == 250 and trees.propCap(200, 2.0) == 400, 'a 200 m cap: 250, 400')
T.check(trees.propCap(250, 1.5) == 350 and trees.propCap(300, 1.5) == 400, '250 x 1.5 -> 350, 300 x 1.5 -> 400')
T.check(trees.propCap(500, 1.5) == 700 and trees.propCap(500, 2.0) == 1000, '500: 700, 1000')
T.check(trees.propCap(530, 1.5) == 700 and trees.propCap(760, 2.0) == 1500, '530 -> 700, 760 -> 1500')
T.check(trees.propCap(1300, 1.1) == 1300, 'no ladder step between: the base kept (never below it)')
T.check(trees.propCap(400, 1.0) == 400 and trees.propCap(nil, 2.0) == nil, 'factor 1: the base; nil stays nil')

-- invalid levels refused, nothing changed
for _, bad in ipairs({ 'max', 'FAR', 'near', '', 1, true }) do
  T.check(trees.setPropDistance(bad) == false and trees.propDistance == 'normal'
    and rawequal(trees.capsNow, trees.GROUP_MAX_M), 'invalid ' .. tostring(bad) .. ': refused')
end
T.check(trees.setPropDistance(nil) == false and trees.propDistance == 'normal', 'nil: refused')

-- far and farther: each scaled cap a ladder value or the base, never below it; the rest read through; nil stays nil
for _, level in ipairs({ 'far', 'farther' }) do
  T.check(trees.setPropDistance(level) == true and trees.propDistance == level, level .. ': set')
  local caps = trees.capsNow
  T.check(not rawequal(caps, trees.GROUP_MAX_M) and getmetatable(caps).__index == trees.GROUP_MAX_M,
    level .. ': a derived table reading through to the registry')
  T.check(trees.bandCapsFn() == trees._bandCapsScaled, level .. ': the scaled band function')
  local bad = {}
  for g, b in pairs(base) do
    local e = caps[g]
    local onLadder = false
    for _, v in ipairs(trees.PROP_LADDER) do if v == e then onLadder = true end end
    if e == nil or e < b or (e ~= b and not onLadder) then bad[#bad + 1] = g end
    if not trees.PROP_CLASS[g] and e ~= b then bad[#bad + 1] = g .. '(unclassed)' end
  end
  T.check(#bad == 0, level .. ': every cap its base or a ladder step above it: ' .. table.concat(bad, ', '))
  T.check(caps.conifer == nil and caps.deciduous == nil and caps.no_such_group == nil, level .. ': uncapped groups nil')
  local cliffy = caps.cliff == base.cliff and caps.rock == base.rock and caps.lampglow == base.lampglow
  T.check(cliffy, level .. ': rocks, cliffs, lamp glow at their base caps')
  -- the band list: as many entries as groups, its distinct edges not more than normal's + 2
  local bands = trees.bandCapsNow()
  local n1, seen1 = distinct(bands)
  local extra = 0
  for v in pairs(seen1) do if not seen0[v] then extra = extra + 1 end end
  T.check(#bands == #normalBands and n1 <= n0 + 2 and extra == 0,
    level .. ': band edges ' .. n1 .. ' (normal ' .. n0 .. '), new values ' .. extra)
  T.check(trees.setPropDistance(level) == false and rawequal(trees.capsNow, caps), level .. ' again: idempotent, same table')
end
T.check(trees.capsNow.door == 150 and trees.capsNow.hydrant == 400 and trees.capsNow.tuft == 250
  and trees.capsNow.signal == 1000 and trees.capsNow.shrub == 350, 'farther: door 150, hydrant 400, tuft 250, signal 1000, shrub 350')
trees.setPropDistance('far')
T.check(trees.capsNow.door == 150 and trees.capsNow.hydrant == 300 and trees.capsNow.tuft == 200
  and trees.capsNow.signal == 700, 'far: door 150, hydrant 300, tuft 200 (ground plants 1.0), signal 700')
T.check(trees.PROP_CLASS.stop_arret == 'sign' and trees.PROP_CLASS.stop_dur == 'sign' and trees.PROP_CLASS.eu_stop_de == 'sign',
  'regional stop signs classed as signs')
T.check(trees.PROP_CLASS.eu_pole_wood_a == 'lamp' and trees.PROP_CLASS.eu_chevron_white_red_l == 'sign'
  and trees.PROP_CLASS.eu_marker_de == 'sign' and trees.PROP_CLASS.fr_speed_warning_sr3a == 'sign'
  and trees.PROP_CLASS.dp_rsignal == 'sign' and trees.PROP_CLASS.dp_rsignal_dwarf == 'sign', 'regional poles, chevrons, markers, radar warnings, railway signals classed')
T.check(trees.capsNow.eu_pole_wood_a == trees.capsNow.fr_wood_pole and trees.capsNow.eu_pole_wood_a > 800,
  'far: eu poles scale like the French wood pole')
T.check(trees.capsNow.stop == 400 and trees.capsNow.stop_arret == 400 and trees.capsNow.stop_dur == 400
  and trees.capsNow.eu_stop_de == 700, 'far: regional stops scale with the stock stop (300 -> 400, 500 -> 700)')
-- a group registered after the switch (town signs, round speed signs, the talus): its own base cap
trees.GROUP_MAX_M.test_late = 333
T.check(trees.capsNow.test_late == 333, 'registered later: its base cap through the registry')
trees.GROUP_MAX_M.test_late = nil
T.check(trees.setPropDistance('normal') == true and rawequal(trees.capsNow, trees.GROUP_MAX_M)
  and trees.bandCapsFn() == trees._bandCapsBase, 'back to normal: the registry and the original band function')
local nb = trees.bandCapsNow()
local same = #nb == #normalBands
for i = 1, #nb do if nb[i] ~= normalBands[i] then same = false end end
T.check(same, 'back to normal: the band list as before')

-- a hydrant 350 m from the car: hidden at normal (200) and far (300), shown at farther (400), removed back at normal;
-- keepupMissing reads the caps in force
files['/t/h'] = '{ groups = { "hydrant" }, items = { {0, 128, 128, 0, 0, 1, 1.0, 0.0} } }'
trees.onTile({ anchorId = 3, key = '0_0', path = '/t/h', n = 1 }, 3)
local car = { x = 128, y = 256 + 350 }
trees.update(3, car)
T.check(count() == 0, 'normal: the hydrant at 350 m not shown')
T.check(#trees.keepupMissing(car.x, car.y, 500) == 0, 'normal: not missing (beyond its cap)')
T.check(trees.debugTiles()['3:0_0'].maxCap == 200, 'normal: maxCap 200')
trees.setPropDistance('far')
T.check(trees.debugTiles()['3:0_0'].pending == true and trees.debugTiles()['3:0_0'].maxCap == 300,
  'far: the tile pending again, maxCap 300')
trees.update(3, car)
T.check(count() == 0, 'far: still not shown (300 m)')
trees.setPropDistance('farther')
T.check(#trees.keepupMissing(car.x, car.y, 500) == 1, 'farther, before the pass: the hydrant missing')
trees.update(3, car)
T.check(count() == 1 and trees.debugTiles()['3:0_0'].maxCap == 400, 'farther: shown, maxCap 400')
T.check(#trees.keepupMissing(car.x, car.y, 500) == 0, 'farther, after the pass: nothing missing')
trees.setPropDistance('normal')
trees.update(3, car)
T.check(count() == 0 and trees.debugTiles()['3:0_0'].maxCap == 200, 'normal again: removed, maxCap 200')
trees.clear()

-- the quick reject follows the caps: with the nearest tree distance (rings out to 900 m) a bus shelter tile 1,500 m
-- out is settled far at normal (900 + 512 < 1500) and skipped; at farther (1200 m) its radius is 1200 + 512, so it
-- is scanned again (setPropDistance's refresh) and no longer flagged far, so not skipped after
trees.setDistance('nearest')
files['/t/b'] = '{ groups = { "busshelter" }, items = { {0, 128, 128, 0, 0, 1, 2.9, 0.0} } }'
trees.onTile({ anchorId = 3, key = '0_0', path = '/t/b', n = 1 }, 3)
local far = { x = 128, y = 256 + 1500 }
trees.update(3, far)
T.check(trees.debugTiles()['3:0_0'].farScan == true and trees.debugTiles()['3:0_0'].maxCap == 600, 'normal: settled far')
trees.scanSkipped = 0
trees.update(3, { x = 141, y = far.y })
T.check(trees.scanSkipped == 1, 'normal: skipped by the quick reject')
trees.setPropDistance('farther')
T.check(trees.debugTiles()['3:0_0'].maxCap == 1200, 'farther: maxCap 1200')
trees.scanSkipped = 0
trees.update(3, { x = 154, y = far.y })
T.check(trees.scanSkipped == 0 and trees.debugTiles()['3:0_0'].farScan == nil, 'farther: scanned, not flagged far')
trees.update(3, { x = 167, y = far.y })
T.check(trees.scanSkipped == 0, 'farther: still scanned on the next pass')
trees.setPropDistance('normal')
trees.update(3, { x = 180, y = far.y })
T.check(trees.debugTiles()['3:0_0'].farScan == true, 'normal again: settled far once more')
trees.clear()
trees.setDistance('normal')

-- New Zealand's shrub caps registered while 'far' is in force (their first tile): the scaled cap, as shrub's
trees.setPropDistance('far')
files['/t/nz'] = '{ groups = { "shrub", "nz_shrub_north", "nz_shrub_south" }, nzp = 1, items = { {1, 128, 128, 0, 0, 1, 1.0, 0.0} } }'
trees.onTile({ anchorId = 3, key = '0_0', path = '/t/nz', n = 1 }, 3)
T.check(trees.GROUP_MAX_M.nz_shrub_north == 250 and trees.GROUP_MAX_M.nz_shrub_south == 250, 'nz: base caps registered')
T.check(trees.capsNow.nz_shrub_north == trees.capsNow.shrub and trees.capsNow.nz_shrub_south == trees.capsNow.shrub
  and trees.capsNow.shrub == 300, 'far: the NZ shrubs scaled as shrub (300)')
T.check(trees.debugTiles()['3:0_0'].maxCap == 300, 'far: the tile takes the scaled cap')
trees.setPropDistance('farther')
T.check(trees.capsNow.nz_shrub_north == 350, 'farther: 350, as shrub')
trees.setPropDistance('far')
trees.clear()
T.check(trees.GROUP_MAX_M.nz_shrub_north == nil and trees.capsNow.nz_shrub_north == nil
  and trees.capsNow.shrub == 300, 'clear under far: the NZ caps gone from the registry and the scaled table')
trees.setPropDistance('normal')

do -- The band key still sums every cap, including duplicates, on or above each draw distance.
  local function upvalue(fn, wanted)
    for i = 1, 60 do
      local name, value = debug.getupvalue(fn, i)
      if not name then break end
      if name == wanted then return value end
    end
  end
  -- The hedge update wraps the original tree pass in updateRows.
  local update = upvalue(trees.update, 'updateRows') or trees.update
  local band = assert(upvalue(update, 'groupBand'), 'groupBand missing from the tree pass')
  local function equivalent()
    local caps = trees.bandCapsNow()
    local _, edges = distinct(caps)
    edges[trees.CLUMP_M] = true
    for edge in pairs(edges) do
      for _, d in ipairs({edge - .0001, edge, edge + .0001}) do
        local expected = d > trees.CLUMP_M and .5 or 0
        for _, cap in ipairs(caps) do
          if d > cap then break end
          expected = expected + cap
        end
        if band(nil, d) ~= expected then return false end
      end
    end
    return true
  end
  for i = 1, 311 do trees.GROUP_MAX_M['test_' .. i] = 450 end
  T.check(equivalent(), 'duplicate caps: same band at, below and above every boundary')
  trees.setPropDistance('far')
  trees.GROUP_MAX_M.test_1 = 451
  T.check(equivalent(), 'updated and scaled caps: unchanged band semantics')
  trees.setPropDistance('normal')
  for i = 1, 311 do trees.GROUP_MAX_M['test_' .. i] = nil end
  T.check(equivalent(), 'fewer distinct caps: old sums discarded')
  local registry = trees.GROUP_MAX_M
  trees.GROUP_MAX_M = {}
  T.check(equivalent(), 'no caps: only the clump boundary')
  trees.GROUP_MAX_M = registry
  T.check(equivalent(), 'restored caps')
end

T.done('test_propdistance')
