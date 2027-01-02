-- luajit mod/tests/test_swapgen.lua
-- A generation swap's commit barrier (roads.lua swapBegin / onSkin {swap} / swapStaged / swapCommit / swapAbort;
-- server earthd Connection.stale_swap): a skin sent with `swap = gen` is STAGED: its parts are made hidden and without
-- collision while the old skin stays exactly as it is, shown and colliding; swapCommit shows the new ones, gives them
-- their collision and takes the old ones out of sight and out of the collision in the same call (the frame core.lua
-- commits the swap's terrain); swapAbort drops what was staged and the old skin is the tile's again. Never an old
-- road surface or sidewalk collision beside the new ground's.
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local S = dofile(dir .. '/stubs.lua')

local function rec()
  return setmetatable({}, { __index = function(_, fn)
    if fn == 'placeRows' or fn == 'placeSpaces' then return nil end
    return function() end
  end })
end
for _, m in ipairs({ 'trees', 'nightlights', 'parking', 'gasstations', 'pumpjacks', 'ambience' }) do
  package.loaded['beamngEarth/' .. m] = rec()
end
rawset(package.loaded['beamngEarth/gasstations'], 'MATERIAL_FILES', {})

local files = {}
readFile = function(p) return files[p] end
jsonDecode = function(s) return assert(load('return ' .. s))() end
local car = { x = 0, y = 0, z = 0 }
getPlayerVehicle = function() return { getPosition = function() return vec3(car.x, car.y, car.z) end,
  getVelocity = function() return vec3(0, 0, 0) end } end

local geodesy = require('beamngEarth/geodesy')
local geotile = require('beamngEarth/geotile')
local roads = require('beamngEarth/roads')
roads.setGeo(true)
roads.setSession('s1')

local gov = {}
function gov:try() return true end
function gov:charge() end
function gov:chargeMotion() end
local LAT, LON = 39.2834, -76.5934
local A = geodesy.newAnchor(LAT, LON)
local gx, gy = geotile.tileOf(LAT, LON)
local key = geotile.key(gx, gy)
local clat, clon = geotile.centre(17, gx, gy)
-- the car far from the tile's sidewalks (their colliders are held while the car stands in their boxes)
car.x, car.y = A:geodeticToWorld(clat, clon, 0)
car.x = car.x + 60
local function run() for _ = 1, 8 do roads.update(gov, 1, car, nil, A) end end

files['/s/rg.json'] = string.format([[{ v = 1, key = "%s", frame = { %.10f, %.10f }, h = "abc",
  bld = { shape = "/s/rg_bld.cdae", pos = { -118, -118, 0 }, pivot = 20, relief = 30 } }]], key, clat, clon)
local function skinOf(tag, parts)
  local x, y = A:geodeticToWorld(clat, clon, 0)
  local s = string.format('{ key = "%s", anchorId = 1, q = 0.03125, pivot = { %f, %f, 10 }', key, x, y)
  for _, w in ipairs(parts or { 'road', 'walk', 'walkcol' }) do
    s = s .. string.format(', %s = { shape = "/s/rs_%s_%s.cdae", pos = { %f, %f, 0 } }', w, tag, w, x - 118, y - 118)
  end
  s = s .. ', colliders = { walk = { { 0, 0, 0, 1, 1, 1 } }, walkcol = { { 0, 0, 0, 1, 1, 1 } } } }'
  files['/s/rs_' .. tag .. '.json'] = s
  return '/s/rs_' .. tag .. '.json'
end
local function objs(tag)
  local out = {}
  for _, o in pairs(S.objects) do
    if o.class == 'TSStatic' then
      local what = tostring(o.fields.shapeName):match('/s/rs_' .. tag .. '_(%w+)%.cdae')
      if what then out[what] = o end
    end
  end
  return out
end
local function count(t) local n = 0; for _ in pairs(t) do n = n + 1 end; return n end

T.check(roads.onTile({ anchorId = 1, key = key, path = '/s/rg.json', n = 0, frame = { clat, clon }, h = 'abc' }, 1, A),
  'the geotile accepted')
T.check(roads.onSkin({ type = 'roads_skin', anchorId = 1, key = key, path = skinOf('old') }, 1), 'the first skin')
run()
local old = objs('old')
T.check(count(old) == 3, 'the old skin: road, walk and its lean collision mesh')
T.check(old.walkcol.fields.collisionType == 'Collision Mesh' and old.road.fields.collisionType == 'None',
  'the old skin collides by its collision mesh')

-- Exercise the actual creation queue, collision rebuild and swapgen car hold.
do
  local swapgen = require('beamngEarth/swapgen')
  local tile = { deck = { shape = '/s/base.cdae', pos = { 0, 0, 0 }, pivot = 0 } }
  local k = geotile.key(gx + 1, gy)
  roads.onTile({ anchorId = 1, key = k, frame = { clat, clon }, h = 'deck-A', data = tile }, 1, A)
  run()
  local function shape(path)
    for _, o in pairs(S.objects) do if o.fields.shapeName == path then return o end end
  end
  local base = shape('/s/base.cdae')
  for _, abort in ipairs({ true, false }) do
    local state = { gen = 41, terrains = {}, t0 = 0, ended = true, skins = 1 }
    roads.swapBegin(41)
    local received = roads.onStageDeck and roads.onStageDeck({ anchorId = 1, key = k, swap = 41,
      path = '/s/new.cdae', h = 'deck-B', pos = { 1, 2, 3 }, pivot = 2 }, 1)
    T.check(received, 'accept the changed exact under the swap token')
    if received then
      local held, answer = false, nil
      local d = { roads = roads, clock = 1, minimized = function() return false end,
        hold = function(on) held = on; return true end,
        send = function(m) answer = m.ok end }
      T.check(swapgen.step(state, d) == nil and not held and answer == nil, 'queued exact prevents commit')
      run()
      local new = shape('/s/new.cdae')
      T.check(new and new.hidden and new.fields.collisionType == 'None' and not base.hidden, 'only old deck is live')
      swapgen.step(state, d)
      T.check(held and new and not new.hidden and new.fields.collisionType == 'Visible Mesh Final'
        and base.hidden and base.fields.collisionType == 'None', 'switch deck collision with car held')
      if abort then
        d.clock = 8
        swapgen.step(state, d)
        T.check(held and not base.hidden and base.fields.collisionType == 'Visible Mesh Final', 'restore old deck')
      end
      roads.update(gov, 1, car, nil, A)
      T.check(swapgen.step(state, d) == nil and held, 'hold through collision reload')
      run()
      swapgen.step(state, d)
      T.check(not held and answer == (not abort), 'release only after installed collision settles')
      run()
      if not abort then
        roads.onTile({ anchorId = 1, key = k, frame = { clat, clon }, h = 'deck-B', data = tile,
          exact = { deck = '/s/new.cdae' } }, 1, A)
        run()
        T.check(shape('/s/new.cdae') == new, 'replacement content adopts the installed deck object')
      end
    end
  end
  roads.onDrop({ key = k, anchorId = 1 })
  run()
end

-- a skin of a swap that is not running is not wanted
T.check(roads.onSkin({ type = 'roads_skin', anchorId = 1, key = key, path = skinOf('x'), swap = 3 }, 1) == false,
  'a staged skin without its swap is refused')
run()
T.check(count(objs('x')) == 0 and count(objs('old')) == 3, '... and nothing changed')

-- ---- staged: the new skin beside the old one, unseen and without collision --------------------------------
roads.swapBegin(7)
T.check(roads.swapStaged(7), 'an empty swap is staged')
roads.onSkin({anchorId=1, key=key, path=skinOf('discarded'), swap=7}, 1)
run()
roads.onSkin({anchorId=1, key=key, path=skinOf('queued'), swap=7}, 1)
T.check(roads.onSkin({ type = 'roads_skin', anchorId = 1, key = key, path = skinOf('new'), swap = 7 }, 1),
  'the staged skin accepted')
T.check(not roads.swapStaged(7), 'not staged while its parts are queued')
run()
T.check(roads.swapStaged(7), 'staged once every part is made')
T.check(roads.swapStaged(7, 3) and roads.swapCount(7) == 3 and count(objs('discarded')) == 0
  and count(objs('queued')) == 0, 'only the last of three staged generations survives')
local new = objs('new')
old = objs('old')
T.check(count(new) == 3, 'the new parts are made')
T.check(count(old) == 3, 'the old parts are all still there')
for w, o in pairs(old) do
  T.check(o.hidden == false, 'the old ' .. w .. ' is still shown')
end
T.check(old.walkcol.fields.collisionType == 'Collision Mesh', 'the old collision mesh still collides')
for w, o in pairs(new) do
  T.check(o.hidden == true, 'the new ' .. w .. ' is hidden')
  T.check(o.fields.collisionType == 'None', 'the new ' .. w .. ' does not collide yet')
end
-- frames go by (the swap's terrain is still being staged): nothing changes
run(); run()
T.check(count(objs('old')) == 3 and objs('old').road.hidden == false and objs('new').road.hidden == true,
  'the stage holds over the frames')
T.check(not roads.swapCommit(8), 'another swap cannot commit it')
T.check(roads.swapCount(7) == 3, 'three parts staged')

-- ---- the commit: one call --------------------------------------------------------------------------------
T.check(roads.swapCommit(7), 'committed')
new = objs('new')
for w, o in pairs(new) do T.check(o.hidden == false, 'the new ' .. w .. ' is shown') end
T.check(new.walkcol.fields.collisionType == 'Collision Mesh', 'the new collision mesh collides')
T.check(new.road.fields.collisionType == 'None' and new.walk.fields.collisionType == 'None',
  'the drawn meshes stay render-only')
for w, o in pairs(objs('old')) do
  T.check(o.hidden == true and o.fields.collisionType == 'None', 'the old ' .. w .. ' is out of sight and collision at once')
end
-- the old objects are KEPT until the commit is known to stand (its terrain imported, the collision in effect)
T.check(count(objs('old')) == 3, 'the old parts are kept, hidden, until the swap is finished')
T.check(not roads.swapSettled(7), 'not settled before the collision was rebuilt')
local r0 = S.calls.reloadCollision or 0
roads.update(gov, 1, car, nil, A)
T.check((S.calls.reloadCollision or 0) == r0 + 1, 'the commit forces a collision rebuild in the next update')
T.check(not roads.swapSettled(7), '... in effect a frame later')
roads.update(gov, 1, car, nil, A)
T.check(roads.swapSettled(7), 'settled: the rebuild ran and a frame has passed')
T.check(count(objs('old')) == 3, 'still kept')
T.check(roads.swapFinish(7), 'finished')
run()
T.check(count(objs('old')) == 0, 'the old parts are deleted after')
T.check(count(objs('new')) == 3, 'the new skin stays')
T.check(roads._swapState() == nil, 'no swap left')

-- ---- the collision waits out a terrain swap's quiet frames -------------------------------------------------
roads.swapBegin(20)
roads.onSkin({ type = 'roads_skin', anchorId = 1, key = key, path = skinOf('q'), swap = 20 }, 1)
run()
T.check(roads.swapStaged(20), 'staged')
roads.swapCommit(20)
roads.terrainSwapped()          -- (core's commitTerrain with a swapped .ter: its collision follows by itself)
r0 = S.calls.reloadCollision or 0
local n = 0
local tEnd = os.clock() + 3
while not roads.swapSettled(20) and os.clock() < tEnd do
  roads.update(gov, 1, car, nil, A)
  n = n + 1
  if roads.swapQuiet() then
    T.check((S.calls.reloadCollision or 0) == r0, 'no collision rebuild in the terrain swap\'s quiet frames')
    T.check(not roads.swapSettled(20), 'and not settled meanwhile')
  end
end
T.check(roads.swapSettled(20) and n >= roads.SWAP_QUIET_FRAMES + 1, 'settled only after the quiet frames and the rebuild')
T.check((S.calls.reloadCollision or 0) == r0 + 1, 'one rebuild')
roads.swapFinish(20)
run()
T.check(count(objs('new')) == 0 and count(objs('q')) == 3, 'the swap stands')

-- ---- a commit taken back (the terrain failed, or the collision never came): the old ground whole ------------
roads.swapBegin(21)
roads.onSkin({ type = 'roads_skin', anchorId = 1, key = key, path = skinOf('u'), swap = 21 }, 1)
run()
roads.swapCommit(21)
T.check(objs('q').road.hidden == true and objs('u').road.hidden == false, 'committed: new shown, old hidden')
T.check(roads.swapUndo(21), 'taken back')
T.check(not roads.swapRolledBack(), 'the rollback\'s collision is still to come')
for w, o in pairs(objs('q')) do T.check(o.hidden == false, 'the old ' .. w .. ' is shown again') end
T.check(objs('q').walkcol.fields.collisionType == 'Collision Mesh' and objs('q').walk.fields.collisionType == 'None'
  and objs('q').road.fields.collisionType == 'None', 'with the collision it had')
for w, o in pairs(objs('u')) do
  T.check(o.hidden == true and o.fields.collisionType == 'None', 'the new ' .. w .. ' is out of sight and collision')
end
do
  local r1 = S.calls.reloadCollision or 0
  local tEnd = os.clock() + 3
  while not roads.swapRolledBack() and os.clock() < tEnd do roads.update(gov, 1, car, nil, A) end
  T.check(roads.swapRolledBack(), 'rolled back: its collision rebuilt and a frame passed')
  T.check((S.calls.reloadCollision or 0) > r1, 'by a rebuild the rollback forced')
end
run()
T.check(count(objs('u')) == 0 and count(objs('q')) == 3, 'the staged parts are gone, the old skin is the tile\'s')
T.check(roads._swapState() == nil, 'no swap left')
T.check(roads.onSkin({ type = 'roads_skin', anchorId = 1, key = key, path = skinOf('new') }, 1), 'an ordinary skin after')
run()
T.check(count(objs('new')) == 3 and count(objs('q')) == 0, 'and the tile takes an ordinary skin after it')

-- ---- staging failures: the swap is not ready, and says why ---------------------------------------------------
roads.swapBegin(30)
local ok30, why30 = roads.swapStaged(30, 1)
T.check(ok30 == false and why30 == nil, 'the server staged a skin that has not come yet: not ready, not failed')
files['/s/none.json'] = nil
T.check(roads.onSkin({ type = 'roads_skin', anchorId = 1, key = key, path = '/s/none.json', swap = 30 }, 1) == false,
  'an unreadable staged skin is refused')
ok30, why30 = roads.swapStaged(30)
T.check(ok30 == false and type(why30) == 'string', 'an unreadable staged skin fails the swap: ' .. tostring(why30))
roads.swapAbort(30)
roads.swapBegin(31)
T.check(roads.onSkin({ type = 'roads_skin', anchorId = 1, key = 'g17_1_1', path = skinOf('x'), swap = 31 }, 1) == false,
  'a staged skin of a tile the mod has not')
T.check(select(2, roads.swapStaged(31)) ~= nil, '... fails the swap')
roads.swapAbort(31)
roads.swapBegin(32)
roads.onSkin({ type = 'roads_skin', anchorId = 1, key = key, path = skinOf('bad2'), swap = 32 }, 1)
local realCreate = createObject
local made32 = 0
createObject = function(class)          -- (the second shape cannot be made)
  made32 = made32 + 1
  if made32 == 2 then error('no such shape') end
  return realCreate(class)
end
run()
createObject = realCreate
local ok32, why32 = roads.swapStaged(32)
T.check(ok32 == false and type(why32) == 'string', 'a part that could not be made fails the swap: ' .. tostring(why32))
T.check(count(objs('new')) == 3 and objs('new').road.hidden == false, 'the old skin untouched')
roads.swapAbort(32)
run()
T.check(count(objs('bad2')) == 0 and count(objs('new')) == 3, 'and whole after the abort')

-- ---- a swap given up: the old ground stays whole ---------------------------------------------------------
roads.swapBegin(9)
T.check(roads.onSkin({ type = 'roads_skin', anchorId = 1, key = key, path = skinOf('bad'), swap = 9 }, 1), 'staged again')
run()
T.check(count(objs('bad')) == 3 and objs('bad').road.hidden == true, 'its parts staged')
T.check(roads.swapAbort(9), 'given up')
run()
T.check(count(objs('bad')) == 0, 'what was staged is gone')
local kept = objs('new')
T.check(count(kept) == 3, 'the skin of before is whole')
for w, o in pairs(kept) do T.check(o.hidden == false, 'its ' .. w .. ' is shown') end
T.check(kept.walkcol.fields.collisionType == 'Collision Mesh', 'and collides')
-- a part still queued when the swap is given up is never made
roads.swapBegin(10)
roads.onSkin({ type = 'roads_skin', anchorId = 1, key = key, path = skinOf('late'), swap = 10 }, 1)
roads.swapAbort(10)
run()
T.check(count(objs('late')) == 0 and count(objs('new')) == 3, 'a staged part queued at the abort is not made')
-- and the tile takes an ordinary skin after it (the old one swapped part by part, as ever)
T.check(roads.onSkin({ type = 'roads_skin', anchorId = 1, key = key, path = skinOf('next') }, 1), 'an ordinary skin after')
run()
T.check(count(objs('next')) == 3 and count(objs('new')) == 0, 'the ordinary swap still works')
for w, o in pairs(objs('next')) do T.check(o.hidden == false, 'its ' .. w .. ' is shown') end

-- ---- a staged skin without sidewalks: the old ones go at the commit ---------------------------------------
roads.swapBegin(11)
roads.onSkin({ type = 'roads_skin', anchorId = 1, key = key, path = skinOf('bare', { 'road' }), swap = 11 }, 1)
run()
T.check(roads.swapStaged(11) and count(objs('next')) == 3, 'staged; the old sidewalks still there')
roads.swapCommit(11)
T.check(objs('next').walk.hidden == true and objs('next').walkcol.fields.collisionType == 'None',
  'the old sidewalks out of sight and collision at the commit')
local tEnd11 = os.clock() + 3
while not roads.swapSettled(11) and os.clock() < tEnd11 do roads.update(gov, 1, car, nil, A) end
T.check(roads.swapSettled(11) and roads.swapFinish(11), 'settled and finished')
run()
T.check(count(objs('next')) == 0 and count(objs('bare')) == 1, 'and deleted after')

-- Cliff contact strips participate in the same atomic swap and rollback, but
-- remain non-colliding overlays throughout it.
require('beamngEarth/cliffcontact').ready = true -- private cache prepared at hello
roads.configureCliffs({available=true, natural=true, roadCuts=true})   -- (hello: cliffs on)
roads.onSkin({anchorId=1,key=key,path=skinOf('cliffold',{'road','cliffStrip1'})},1)
run()
T.check(count(objs('cliffold'))==2, 'cliff contact skin installed')
roads.swapBegin(39)
roads.onSkin({anchorId=1,key=key,path=skinOf('cliffnew',{'road','cliffStrip1'}),swap=39},1)
run()
T.check(roads.swapStaged(39) and objs('cliffnew').cliffStrip1.hidden, 'cliff contact staged out of sight')
T.check(roads.swapCommit(39), 'cliff contact committed')
T.check(objs('cliffold').cliffStrip1.hidden and not objs('cliffnew').cliffStrip1.hidden, 'cliff contact switches atomically')
T.check(objs('cliffnew').cliffStrip1.fields.collisionType=='None', 'cliff contact remains render-only')
T.check(roads.swapUndo(39), 'cliff contact commit can be rolled back')
run()
T.check(not objs('cliffold').cliffStrip1.hidden and objs('cliffold').cliffStrip1.fields.collisionType=='None',
  'rollback restores old contact without collision')
T.check(count(objs('cliffnew'))==0, 'rolled-back cliff contact is removed')
roads.configureCliffs(nil)

-- ---- puddles over a swap (Codex, 2026-12-29): only the skin that is drawn counts, and only it is shown ----------
do
  local at = vec3(car.x, car.y, 1)
  local north = vec3(0, 1, -0.2)
  local function box(o) o.getWorldBox = function()
    return { minExtents = vec3(car.x - 100, car.y - 100, 0), maxExtents = vec3(car.x + 100, car.y + 100, 2) } end end
  roads.onSkin({ anchorId = 1, key = key, path = skinOf('wet', { 'road', 'puddle' }) }, 1)
  run()
  local was = objs('wet').puddle
  box(was)
  T.check(was.hidden and roads.puddleAhead(at, north, 80), 'a puddle there, hidden while dry')
  roads.swapBegin(50)
  roads.onSkin({ anchorId = 1, key = key, path = skinOf('bare', { 'road' }), swap = 50 }, 1)
  run()
  T.check(roads.puddleAhead(at, north, 80), 'staged: the old skin still is the one drawn')
  T.check(roads.swapCommit(50) and not roads.puddleAhead(at, north, 80), 'committed: the outgoing puddle is not there any more')
  T.check(roads.setPuddles(true) == 0 and was.hidden, 'the rain starts before the swap is finished: it stays hidden')
  T.check(roads.swapUndo(50) and not was.hidden and roads.puddleAhead(at, north, 80), 'taken back: there, and shown in the rain')
  run()
  roads.swapBegin(51)
  roads.onSkin({ anchorId = 1, key = key, path = skinOf('wet2', { 'road', 'puddle' }), swap = 51 }, 1)
  run()
  roads.swapCommit(51)
  box(objs('wet2').puddle)
  T.check(was.hidden and not objs('wet2').puddle.hidden and roads.puddleAhead(at, north, 80), 'a new skin with a puddle: that one')
  T.check(roads.setPuddles(false) == 1 and objs('wet2').puddle.hidden, 'dry: hidden')
  T.check(roads.setPuddles(true) == 1 and was.hidden and not objs('wet2').puddle.hidden, 'wet again: only the new one')
  roads.setPuddles(false)
  roads.swapFinish(51)
  run()
end

-- ---- the level ends with a swap under way: nothing of it is left ------------------------------------------------
-- A model bridge's approach survives a real staged skin commit and rollback.
roads.onDrop({key=key, anchorId=1}); run()
files['/s/rg_ramp.json'] = string.format('{v=1,key="%s",frame={%.10f,%.10f},h="ramp",bridgeInputsHash="ramp"}', key, clat, clon)
T.check(roads.onTile({anchorId=1,key=key,path='/s/rg_ramp.json',frame={clat,clon},h='ramp'},1,A), 'model bridge content')
roads.onSkin({anchorId=1,key=key,path=skinOf('ramp_old', {'road','modelRampCol'})},1)
run(); roads.collisionRebuilt()
T.check(roads.deckAt(car.x, car.y) == 'ready', 'first ramp solid')
roads.swapBegin(42)
roads.onSkin({anchorId=1,key=key,path=skinOf('ramp_new', {'road','modelRampCol'}),swap=42},1)
run()
T.check(roads.swapStaged(42) and roads.swapCommit(42), 'commit next ramp')
run(); roads.collisionRebuilt(); run()
T.check(roads.deckAt(car.x, car.y) == 'ready', 'committed ramp collision is ready')
T.check(roads.swapUndo(42), 'ramp swap can roll back')
run(); roads.collisionRebuilt(); run()
T.check(roads.deckAt(car.x, car.y) == 'ready', 'rolled-back ramp collision is ready')

roads.swapBegin(40)
roads.onSkin({ type = 'roads_skin', anchorId = 1, key = key, path = skinOf('end'), swap = 40 }, 1)
run()
roads.swapCommit(40)
roads.reset()
T.check(roads._swapState() == nil and roads.swapRolledBack(), 'reset forgets the swap')
T.check(roads.swapStaged(40) == false and not roads.swapCommit(40) and not roads.swapFinish(40), 'and it cannot go on')
T.done('test_swapgen')
