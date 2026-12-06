-- Modded cars in the traffic (the window's "Mod cars in traffic", off by default). BeamNG.Earth's traffic is the
-- game's simple traffic stand-ins (simple_traffic) only; with this on, up to MAX installed mod cars (Type Car or
-- Truck, not police builds) join it, one at a time EVERY_S apart: each is spawned high above the player (out of
-- sight), put into the game's traffic (gameplay_traffic.insertTraffic, kept out of the active pool so it is never
-- hidden) and sent by the traffic to a spot out of sight (forceTeleport), from where it drives and respawns like any
-- other traffic car. A full mod car is heavy (its first spawn loads it: a hitch of a second or more), hence few.
local MC = {}

MC.GROUP = 'tdsModCars'
MC.MAX = 3               -- the window's default
MC.FIRST_S = 10          -- the first one this long after the traffic is on
MC.EVERY_S = 20          -- the next one this long after the last
MC.ABOVE_M = 400         -- spawned this high above the player
MC.CHECK_S = 2           -- still up there this long after the teleport: tried again ...
MC.TRIES = 3             -- ... this many times, then deleted
MC.UP_M = 150
-- BeamNG.Earth's respawn launch spins the tyres up in one physics step (beamngEarth_spawnMotion: a push on every node
-- of the wheel within 0.35-1.6 of its radius), made for the simple traffic cars. A full mod car came out of every respawn
-- with 190-330 damage and stopped dead within 3 s, standing in the lane until respawned again (an Audi A7, three times
-- in 50 s; the player and two more cars ran into it: in game 2026-11-29 17:20). In a mod car's vehicle Lua the module
-- is stood in for by one doing nothing: Earth's command finds it and loads no other (the push along stays).
-- (the module there before kept in _tdsSpawnMotion0, false: none, for MC.UNPATCH)
MC.NO_SPIN = 'if _tdsSpawnMotion0 == nil then _tdsSpawnMotion0 = beamngEarth_spawnMotion or false end '
  .. 'beamngEarth_spawnMotion = { applyRollingSpeed = function() return "skipped: mod car" end }'
-- ... and that was not all of it: with the spin gone a Soarer still came out of every respawn launch with 90-250 damage
-- and stood braking for up to 45 s (17:31), while its first spawn, not launched, drove off whole. Earth's launch calls
-- thrusters.applyVelocity(v) with no time: the body's cluster without the wheels (thrusters.lua) is brought to speed
-- within one frame, yanked over its standing wheels: a simple car takes it, a full one has its suspension and driveline
-- torn. The game's own respawn speed (traffic/vehicle.lua) gives it 0.25 s. In a mod car the push is spread over
-- PUSH_S at the least: it still starts at speed, without the yank.
MC.PUSH_S = 0.5
-- ... and in a mod car the push is to PUSH_MAX_MS (50 km/h) at most: pushed to ~87 km/h a VAZ 2106 (75 hp, rear drive)
-- was still in first gear, its engine braking the rear wheels, which stepped out: it ended across the player's lane
-- twice in 15 s, and the player hit it at 160 km/h (in game 2026-11-30 23:20). Its own drive takes it on from there.
-- (The stock traffic cars get the soft push without the cap: SOFT_LAUNCH, as the game's own respawn speed.)
MC.PUSH_MAX_MS = 14
-- (... and either one is capped by _tdsPushCap too, while it is set: the car ahead in its lane, S.pushCap; 0: no push)
local function softPush(cap)
  return MC.NO_SPIN .. '\nif thrusters and type(thrusters.applyVelocity) == "function" and not _tdsSoftPush2 then '
    .. '_tdsSoftPush2 = _tdsSoftPush or thrusters.applyVelocity; thrusters.applyVelocity = function(vel, dt, node) '
    .. 'if not dt or dt < ' .. MC.PUSH_S .. ' then dt = ' .. MC.PUSH_S .. ' end '
    .. 'local _m = ' .. (cap or 1e9) .. ' if type(_tdsPushCap) == "number" and _tdsPushCap < _m then _m = _tdsPushCap end '
    .. 'if _m < 1e9 then local _ok, _l = pcall(function() return vel:length() end) '
    .. 'if _ok and _l and _l > _m then if _m <= 0 then return end vel = vel * (_m / _l) end end '
    .. 'return _tdsSoftPush2(vel, dt, node) end end'
end
MC.NO_LAUNCH = softPush(MC.PUSH_MAX_MS)       -- a mod car
MC.SOFT_LAUNCH = softPush(nil)                -- a stock traffic car
-- Both taken out again (the car given back to the game, the styles switched off or unloaded): thrusters.applyVelocity
-- and beamngEarth_spawnMotion as they were before, no push cap left.
MC.UNPATCH = 'if _tdsSoftPush2 and thrusters then thrusters.applyVelocity = _tdsSoftPush2 end _tdsSoftPush2 = nil '
  .. 'if _tdsSpawnMotion0 ~= nil then beamngEarth_spawnMotion = _tdsSpawnMotion0 or nil _tdsSpawnMotion0 = nil end '
  .. '_tdsPushCap = nil'
-- (should one break all the same:) a mod car standing still STUCK_S (active, its own driving, no car within STUCK_AHEAD_M ahead, no junction near) is
-- broken all the same: taken away like a respawn, seen or not (standing in the lane, it was run into, the player too).
MC.STUCK_S = 12
MC.STUCK_AHEAD_M = 40
MC.STUCK_MS = 1
MC.HIDDEN_S = 2          -- faded out this long, still here: sent elsewhere; twice as long: made visible again

local function lower(s) return type(s) == 'string' and s:lower() or '' end

-- Pure: a model or config entry of core_vehicles official (BeamNG's own)? (as core_multiSpawn's isOfficialSource)
function MC.official(d)
  if type(d) ~= 'table' then return false end
  if d.aggregates and d.aggregates.Source and d.aggregates.Source['BeamNG - Official'] then return true end
  return d.Source == 'BeamNG - Official'
end

-- Pure: the mod cars to draw from: models (core_vehicles.getModelList().models), getModel(key) -> {configs}.
-- -> { {model, config} ... } sorted
-- A mod car that "crashes" standing (under SPAWN_CRASH_MS) within SPAWN_CRASH_S of its spawn, BAD_AFTER times, is left
-- out for good (settings modCarsBad): the stock traffic takes a damage jump of 1000+ in a tick for a crash, stops the car
-- and has every traffic car round it pull over. A Passat B5 mod came out of every spawn with ~2,600-3,000 damage
-- standing still (its own beams settling), 0.2-0.4 s after each: it stood in its lane after every respawn, the cars
-- round it stopped, and the player ran into it at 165 km/h (in game 2026-12-01 13:42).
MC.SPAWN_CRASH_S = 4
MC.SPAWN_CRASH_MS = 8
MC.BAD_AFTER = 2
-- Pure: list without the entries of the models in bad (model -> true).
function MC.withoutBad(list, bad)
  if not bad or next(bad) == nil then return list end
  local out = {}
  for _, e in ipairs(list or {}) do if not bad[e.model] then out[#out + 1] = e end end
  return out
end
-- Pure: a crash (speed m/s, s since the car's spawn) one of those?
function MC.spawnCrash(speed, sinceSpawn)
  return sinceSpawn ~= nil and sinceSpawn <= MC.SPAWN_CRASH_S and (tonumber(speed) or 0) < MC.SPAWN_CRASH_MS
end

function MC.candidates(models, getModel)
  local list = {}
  for key, m in pairs(models or {}) do
    local typ = lower(m.Type)
    if not MC.official(m) and (typ == 'car' or typ == 'truck') then
      local ok, md = pcall(getModel, key)
      local configs = ok and type(md) == 'table' and md.configs or nil
      for ck, c in pairs(configs or {}) do
        local ct = type(c) == 'table' and lower(c.Type) or 'none'
        -- (not the player's own saved configurations, Source "Custom": test builds such as "test handling")
        if type(c) == 'table' and not MC.official(c) and c.Source ~= 'Custom' and lower(c['Config Type']) ~= 'police'
            and (ct == '' or ct == 'car' or ct == 'truck') then
          list[#list + 1] = { model = key, config = ck }
        end
      end
    end
  end
  table.sort(list, function(a, b) return a.model == b.model and a.config < b.config or a.model < b.model end)
  return list
end

-- Pure: one to spawn, a model not on the road yet if there is one (have: model -> count), each model as likely
-- whatever its number of configs. rnd() -> [0, 1). -> entry | nil
function MC.pick(list, have, rnd)
  local byModel, models = {}, {}
  for _, e in ipairs(list or {}) do
    if not byModel[e.model] then byModel[e.model] = {} models[#models + 1] = e.model end
    table.insert(byModel[e.model], e)
  end
  if not models[1] then return nil end
  local fresh = {}
  for _, m in ipairs(models) do if not (have and have[m]) then fresh[#fresh + 1] = m end end
  local from = fresh[1] and fresh or models
  local m = from[math.min(#from, math.floor(rnd() * #from) + 1)]
  local cs = byModel[m]
  return cs[math.min(#cs, math.floor(rnd() * #cs) + 1)]
end

return MC
