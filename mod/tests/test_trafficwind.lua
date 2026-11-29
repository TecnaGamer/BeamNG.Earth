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

tw.DEFAULT = 1
-- engine side: cars that remember the wind last queued to them; the stock broadcast (environment.lua applyGroundWind,
-- run by its onVehicleSpawned / onVehicleResetted for ANY car) queues the plain wind to every car
local cars = {}
local function car(id, jbeam, cfg)
  local v = { partConfig = cfg, wind = { 0, 0 }, lookups = 0 }
  function v:getID() return id end
  function v:getJBeamFilename() v.lookups = v.lookups + 1; return jbeam end
  function v:queueLuaCommand(s)
    local x, y = s:match('obj:setWind%(([%-%d%.]+),([%-%d%.]+),0%)')
    self.wind = { tonumber(x), tonumber(y) }
  end
  cars[id] = v
  return v
end
car(1, 'covet', 'vehicles/covet/15le_A.pc')                                -- the player's full car
car(2, 'simple_traffic', 'vehicles/simple_traffic/covet_base.pc')
car(3, 'simple_traffic', 'vehicles/simple_traffic/midsize_dx.pc')
car(4, 'simple_traffic', 'vehicles/simple_traffic/bx_base_coupe.pc')       -- factor 1: never written
getObjectByID = function(id) return cars[id] end
getAllVehicles = function() local t = {} for id = 1, 9 do if cars[id] then t[#t + 1] = cars[id] end end return t end
local GX, GY = 10, 0
local function broadcast() for _, c in pairs(cars) do c.wind = { GX, GY } end end   -- the stock handler
local function weatherWrite(x, y) GX, GY = x, y; broadcast(); tw.refresh(x, y) end
local owned = true
local function owns(x, y) return owned and math.abs(GX - x) < 0.15, GX, GY end
local function wind(id) return cars[id].wind[1] end

weatherWrite(0, 0)
tw.update(owns)
T.check(wind(2) == 0 and not tw.active(), 'no wind: nothing scaled, nothing held')
weatherWrite(10, 0)
T.check(wind(1) == 10 and wind(2) == 4 and wind(3) == 1 and wind(4) == 10, 'a wind: the two scaled cars only: ' .. wind(2) .. ' ' .. wind(3))
local w0 = tw.writes
tw.update(owns)
T.check(tw.writes == w0, 'nothing marked: no work')

-- any reset or spawn: the stock broadcast reaches every car; one repair of ALL scaled cars the next frame
broadcast(); tw.onVehicleResetted(1)                        -- the player's full car
T.check(wind(2) == 10, 'the broadcast un-scaled the traffic')
tw.onVehicleSpawned(9); tw.onVehicleResetted(1)             -- several events in a frame: one repair
tw.update(owns)
T.check(wind(2) == 4 and wind(3) == 1 and wind(1) == 10 and wind(4) == 10, 'a full car reset: all traffic scaled again')
T.check(tw.writes == w0 + 2, 'two cars written, once: ' .. (tw.writes - w0))
tw.update(owns)
T.check(tw.writes == w0 + 2, 'coalesced')
-- a car spawned later is found (its factor read at its spawn)
car(5, 'simple_traffic', 'vehicles/simple_traffic/pickup_d15.pc')
tw.FACTORS.pickup = 0.5
broadcast(); tw.onVehicleSpawned(5)
tw.update(owns)
T.check(wind(5) == 5 and wind(2) == 4, 'a new traffic car and the old ones')
-- the vehicle list is not read again by a plain wind change (a 4 Hz gust), nor the jbeam
local lookups = cars[2].lookups
weatherWrite(12, 0)
weatherWrite(8, 0)
T.check(cars[2].lookups == lookups and wind(2) == 8 * 0.4, 'a gust: no lookups, scaled: ' .. wind(2))

-- the weather yields (Off, mission): the plain wind back to the scaled cars, forgotten
owned = false
broadcast(); tw.onVehicleResetted(1)
tw.update(owns)
T.check(wind(2) == 8 and wind(3) == 8 and not tw.active(), 'not owned any more: the plain wind, nothing replayed')
tw.update(owns)
owned = true
weatherWrite(8, 0)
T.check(wind(2) == 3.2, 'owned again')
tw.release(GX, GY)
T.check(wind(2) == 8 and wind(3) == 8 and not tw.active(), 'release (Off): plain wind to the scaled cars')
tw.ensure(8, 0)
T.check(tw.active() and wind(2) == 3.2, 'the weather writes nothing (same vector) but takes the traffic over again')
tw.forget()
T.check(not tw.active(), 'forget')
broadcast(); tw.onVehicleResetted(1); tw.update(owns)
T.check(wind(2) == 8, 'forgotten: no repair')
tw.refresh(0.01, 0)
tw.onVehicleSpawned(2)
tw.update(owns)
T.check(not tw.active() and wind(2) == 8, 'a wind weaker than the floor counts as none')
tw.FACTORS, tw.DEFAULT = saved.f, saved.d
T.done('test_trafficwind')
