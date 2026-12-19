-- Working beside hwTraffic (lua/ge/extensions/beamngEarth/trafficstyles/hwcompat.lua), its modules mocked.
-- luajit mod/tests/test_trafficstyles_hwcompat.lua  (traffic driver styles, ported from the add-on's tests)
--
local HERE = (((arg and arg[0]) or ''):match('^(.*)[/\\]') or '.')
package.path = HERE .. '/../beamng_earth/lua/ge/extensions/?.lua;' .. HERE .. '/../beamng_earth/lua/vehicle/extensions/?.lua;' .. package.path
local pass, fail = 0, 0
local function check(name, ok, extra)
  if ok then pass = pass + 1 else fail = fail + 1 print('FAIL ' .. name .. (extra ~= nil and (' ' .. tostring(extra)) or '')) end
end

local H = require('beamngEarth/trafficstyles/hwcompat')

-- without it: nothing taken, always room, no summary
check('not loaded: off', H.on() == false)
check('not loaded: nothing taken', H.taken(5) == false)
check('not loaded: room', H.room() == true)
check('not loaded: no summary', H.summary() == nil)
check('not loaded: not called by it', H.calledByIt(3) == false)

-- loaded, on
local enabled = true
hwTraffic_main = { isEnabled = function() return enabled end }
local real = { byVid = { [10] = {} }, byTrailer = { [11] = {} }, pool = { {}, {} } }
local world = { state = 'on', parked = { [20] = true }, target = 4, active = 3 }
package.loaded['hwTraffic/real'] = real
package.loaded['hwTraffic/worldtraffic'] = world
check('on', H.on() == true)
check('its pool car taken', H.taken(10) == true)
check('its trailer taken', H.taken(11) == true)
check('a car it parked taken', H.taken(20) == true)
check('a game car of ours not taken', H.taken(30) == false)
check('budget 3 of 4: room', H.room() == true)
world.active = 4
check('budget 4 of 4: no room', H.room() == false)
world.state = 'starting'
check('its roads not shared yet: room', H.room() == true)
world.state = 'on'
world.target = nil
check('no budget known: room', H.room() == true)
world.target = 4
local s = H.summary()
check('summary', s and s.on and s.pool == 2 and s.parked == 1 and s.target == 4 and s.active == 4)

-- switched off in its menu: nothing of it counts
enabled = false
check('off: not on', H.on() == false)
check('off: its cars not taken (they are the game\'s again)', H.taken(10) == false and H.taken(20) == false)
check('off: room', H.room() == true)
enabled = true
hwTraffic_main.isEnabled = function() error('boom') end
check('isEnabled failing: off', H.on() == false)
hwTraffic_main.isEnabled = nil
check('no isEnabled: on', H.on() == true)

-- who called: from a chunk of its code (through pcall, as its worldtraffic.call does), or not
local function guarded() return H.calledByIt(3) end
local fromIt = load('local f = ... local ok, r = pcall(f) return r', '@/lua/ge/extensions/hwTraffic/worldtraffic.lua')
local fromUs = load('local f = ... local ok, r = pcall(f) return r', '@/lua/ge/extensions/trafficDriverStyles.lua')
check('called from hwTraffic: yes', fromIt(guarded) == true)
check('called from elsewhere: no', fromUs(guarded) == false)
check('called directly: no', guarded() == false)

-- on one of its highways (its own pure test on its corridor)
hwTraffic_main.isEnabled = function() return enabled end
local asked
world.onHighway = function(cor, x, y, hx, hy) asked = { cor, x, y, hx, hy } if x > 100 then return 'cw1', 50, 0.5 end return nil end
check('highway: no corridor loaded, no', H.onItsHighway(200, 0, 1, 0) == false)
world.W = { cor = { name = 'I 405' } }
check('highway: on it', H.onItsHighway(200, 5, 0, 1) == true and asked[1].name == 'I 405' and asked[2] == 200 and asked[5] == 1)
check('highway: off it', H.onItsHighway(50, 5, 0, 1) == false)
world.onHighway = function() error('boom') end
check('highway: an error inside, no', H.onItsHighway(200, 5, 0, 1) == false)
enabled = false
world.onHighway = function() return 'cw1' end
check('highway: switched off, no', H.onItsHighway(200, 5, 0, 1) == false)
enabled = true
world.W = nil

-- its model cars (drawn only) into the list our cars look at
do
  local cA = { id = 3, tier = 'micro', v = 25, camD = 100 }
  local cB = { id = 4, tier = 'real', v = 25, camD = 100 }
  local cC = { id = 5, tier = 'puppet', v = 20, camD = 2000 }
  local cD = { id = 6, tier = 'near', v = 20, camD = 300 }
  hwTraffic_main.S = { cor = { order = { 'a', 'b' } }, W = { mic = { a = { cars = { cA, cB } }, b = { cars = { cC, cD } } } } }
  hwTraffic_main.poseOf = function(c)
    if c == cA then return 300, 0, 1, -1, 0 end
    if c == cD then return 900, 0, 1, 1, 0 end
    return 200, 0, 1, 1, 0
  end
  local objs = { [77] = { pos = { x = 0, y = 0 } } }
  local n = H.addModelCars(objs, 0, 0)
  local o = objs[H.MODEL_KEY - 3]
  check('model cars: the near one in', n == 1 and o and o.pos.x == 300 and o.vel.x == -25 and o.hwModel, n)
  check('model cars: its soft body not twice', objs[H.MODEL_KEY - 4] == nil)
  check('model cars: far ones out', objs[H.MODEL_KEY - 5] == nil and objs[H.MODEL_KEY - 6] == nil)
  check('model cars: ours kept', objs[77] ~= nil)
  enabled = false
  check('model cars: switched off, none', H.addModelCars({}, 0, 0) == 0)
  enabled = true
  hwTraffic_main.S, hwTraffic_main.poseOf = nil, nil
  check('model cars: an older build, none', H.addModelCars({}, 0, 0) == 0)
end

print(string.format('%d passed, %d failed', pass, fail))
os.exit(fail == 0 and 0 or 1)
