-- luajit mod/tests/test_trafficwind.lua  (the scaled wind of the game's simple_traffic cars, trafficwind.lua): the
-- model key of a part config, the factor per car (1 for every car but simple_traffic), which cars are handed a scaled
-- wind, the command, and the engine side: no work without a wind of ours, only simple_traffic cars written to, spawned /
-- reset cars again at the next frame, a wind that ends clears everything.
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
dofile(dir .. '/stubs.lua')
local tw = require('beamngEarth/trafficwind')

T.check(tw.modelKey('vehicles/simple_traffic/covet_base.pc') == 'covet', 'key of a config path')
T.check(tw.modelKey('covet_base') == 'covet', 'key of a bare name')
T.check(tw.modelKey('vehicles/simple_traffic/etk800_eu_high_sedan.pc') == 'etk800', 'digits stay in the key')
T.check(tw.modelKey(nil) == nil and tw.modelKey(5) == nil and tw.modelKey('') == nil, 'no key without a name')

local saved = { f = tw.FACTORS, d = tw.DEFAULT }
tw.FACTORS = { covet = 0.4, midsize = 0.1 }
tw.DEFAULT = 0.7
T.check(tw.factorFor('covet', 'vehicles/covet/15le_A.pc') == 1, 'a full car: unchanged')
T.check(tw.factorFor('simple_traffic', 'vehicles/simple_traffic/covet_base.pc') == 0.4, 'listed model')
T.check(tw.factorFor('simple_traffic', 'vehicles/simple_traffic/midsize_dx_parked.pc') == 0.1, 'parked config of a model')
T.check(tw.factorFor('simple_traffic', 'vehicles/simple_traffic/zzz_x.pc') == 0.7, 'unlisted model: the default')
T.check(tw.factorFor('simple_traffic', nil) == 0.7, 'unknown config: the default')

local t = tw.targets({ { id = 1, jbeam = 'covet', config = 'x.pc' },
  { id = 2, jbeam = 'simple_traffic', config = 'vehicles/simple_traffic/covet_base.pc' },
  { id = 3, jbeam = 'simple_traffic', config = 'vehicles/simple_traffic/pickup_d15.pc' } })
T.check(#t == 2 and t[1].id == 2 and t[1].f == 0.4 and t[2].id == 3 and t[2].f == 0.7, 'only simple_traffic cars are targets')
T.check(#tw.targets({ { id = 4, jbeam = 'simple_traffic', config = 'covet_base' } }) == 1, 'one target')
tw.DEFAULT = 1
tw.FACTORS = {}
T.check(#tw.targets({ { id = 5, jbeam = 'simple_traffic', config = 'covet_base' } }) == 0, 'factor 1: no targets')
tw.FACTORS = { covet = 0.4, midsize = 0.1 }
tw.DEFAULT = 0.7
T.check(tw.command(10, -5, 0.5) == 'obj:setWind(5.0000,-2.5000,0)', 'the command: ' .. tw.command(10, -5, 0.5))

-- engine side
local sent = {}
local function car(id, jbeam, cfg)
  local v = { partConfig = cfg }
  function v:getID() return id end
  function v:getJBeamFilename() return jbeam end
  function v:queueLuaCommand(s) sent[#sent + 1] = { id = id, s = s } end
  return v
end
local cars = { [1] = car(1, 'covet', 'vehicles/covet/15le_A.pc'),
  [2] = car(2, 'simple_traffic', 'vehicles/simple_traffic/covet_base.pc'),
  [3] = car(3, 'simple_traffic', 'vehicles/simple_traffic/midsize_dx.pc') }
getObjectByID = function(id) return cars[id] end
getAllVehicles = function() return { cars[1], cars[2], cars[3] } end

tw.refresh(0, 0)
tw.update()
T.check(#sent == 0, 'no wind: nothing written')
tw.refresh(10, 0)
T.check(#sent == 2 and sent[1].id == 2 and sent[2].id == 3, 'a wind: the two simple_traffic cars only')
T.check(sent[1].s == 'obj:setWind(4.0000,0.0000,0)' and sent[2].s == 'obj:setWind(1.0000,0.0000,0)', 'scaled per model')
sent = {}
tw.update()
T.check(#sent == 0, 'nothing pending: no work')
tw.onVehicleResetted(2)
tw.onVehicleSpawned(1)
T.check(#sent == 0, 'the hooks only mark')
tw.update()
T.check(#sent == 1 and sent[1].id == 2, 'a reset simple_traffic car: written again next frame (the full car not)')
sent = {}
tw.refresh(nil)
tw.onVehicleSpawned(2)
tw.update()
T.check(#sent == 0 and tw._wind() == nil, 'wind of ours gone: nothing written, nothing marked')
tw.refresh(0.01, 0)
tw.onVehicleSpawned(2)
tw.update()
T.check(#sent == 0, 'a wind weaker than the floor counts as none')
tw.FACTORS, tw.DEFAULT = saved.f, saved.d
T.done('test_trafficwind')
