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
MC.WAKE_S = 3            -- a resting one (one too many for now, trafficstyles.lua M._modCarRest) woken this long after the last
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
-- ... and after the push the car goes straight into the gear for its speed (lua/vehicle/extensions/beamngEarth/trafficstyles/
-- launchGear.lua: left in first, an engine far past its revs braked the driven wheels; the arcade shifting goes up one
-- gear at a time, and only off the brakes). Loaded here, with the wrapper that starts it.
MC.GEAR_LOAD = '\nif not beamngEarth_trafficstyles_launchGear and extensions and extensions.load then '
  .. 'pcall(extensions.load, "beamngEarth_trafficstyles_launchGear") end'
-- ... and the warm engine (warmEngine.lua: no vapour from a cold exhaust in winter), in every car the same way
MC.WARM_LOAD = '\nif not beamngEarth_trafficstyles_warmEngine and extensions and extensions.load then '
  .. 'pcall(extensions.load, "beamngEarth_trafficstyles_warmEngine") end'
-- ... and the simplified cars' power at speed (topSpeed.lua: nothing in any other car)
MC.TOP_LOAD = '\nif not beamngEarth_trafficstyles_topSpeed and extensions and extensions.load then '
  .. 'pcall(extensions.load, "beamngEarth_trafficstyles_topSpeed") end'
-- ... and a mod car's push goes on after it, softly, to the speed asked for (modPush.lua: left at 50 km/h, or not launched
-- at all, it crawled away in front of everyone)
MC.MOD_LOAD = '\nif not beamngEarth_trafficstyles_modPush and extensions and extensions.load then '
  .. 'pcall(extensions.load, "beamngEarth_trafficstyles_modPush") end'
-- ... and a car with a post-crash brake is pushed no harder than SOFT_MS2: it takes 50 m/s2 for a crash, and braked to a
-- stop on an empty road right after its launch
MC.SOFT_MS2 = 20
MC.SOFT_FOR = 'if controller and controller.getControllersByType then '
  .. 'local _ok, _c = pcall(controller.getControllersByType, "braking/postCrashBrake") '
  .. 'if _ok and type(_c) == "table" and next(_c) then local _okL, _l = pcall(function() return vel:length() end) '
  .. 'if _okL and _l then dt = math.max(dt, _l / ' .. MC.SOFT_MS2 .. ') end end end '
local function softPush(cap, secs, ms2)
  secs = secs or MC.PUSH_S
  return MC.NO_SPIN .. '\nif thrusters and type(thrusters.applyVelocity) == "function" and not _tdsSoftPush2 then '
    .. '_tdsSoftPush2 = _tdsSoftPush or thrusters.applyVelocity; thrusters.applyVelocity = function(vel, dt, node) '
    .. 'if not dt or dt < ' .. secs .. ' then dt = ' .. secs .. ' end '
    .. 'local _m = ' .. (cap or 1e9) .. ' if type(_tdsPushCap) == "number" and _tdsPushCap < _m then _m = _tdsPushCap end '
    .. 'local _ask if _m < 1e9 then local _ok, _l = pcall(function() return vel:length() end) '
    .. 'if _ok and _l and _l > _m then if _m <= 0 then return end vel = vel * (_m / _l) _ask = _l end end '
    .. MC.SOFT_FOR
    .. (cap and 'if beamngEarth_trafficstyles_modPush then if _ask and type(_tdsPushCap) == "number" then _ask = math.min(_ask, _tdsPushCap) end '
      .. 'if _ask and _ask <= _m then _ask = nil end pcall(beamngEarth_trafficstyles_modPush.start, _ask, dt, ' .. (ms2 or 4) .. ') end ' or '')
    .. 'local _r = _tdsSoftPush2(vel, dt, node) '
    .. 'if beamngEarth_trafficstyles_launchGear then pcall(beamngEarth_trafficstyles_launchGear.arm, dt) end return _r end end'
    .. MC.GEAR_LOAD .. MC.WARM_LOAD .. MC.TOP_LOAD .. (cap and MC.MOD_LOAD or '')
end
MC.NO_LAUNCH = softPush(MC.PUSH_MAX_MS)       -- a mod car
MC.SOFT_LAUNCH = softPush(nil)                -- a stock traffic car

-- Semis from hwTraffic: its one-vehicle light semi (the
-- tractor and a 53 ft box hinged at the kingpin, vehicles/us_semi/hwt_articulated*.pc in ITS zip), spawned out of the
-- installed hwTraffic into the game's traffic the way the mod cars are. Nothing of it is in this mod: without hwTraffic
-- installed there are none. With the dry van's own look when hwTraffic has made those meshes on this PC (hwt_dryvan.dae).
MC.SEMI_MODEL = 'us_semi'
MC.SEMI_DIR = '/vehicles/us_semi/'
MC.SEMI_SETTLE_S = 10      -- the files first seen this long ago (hwTraffic writing the meshes reloads every us_semi)
MC.SEMI_PUSH_MS = 22       -- a respawned one brought to 80 km/h at most ...
MC.SEMI_PUSH_S = 1.5       -- ... over this long (21 m and 13 t: 0.5 s would jerk the hinge)
MC.SEMI_ROAD_MS = 16.4     -- on roads of 60 km/h and up, or two lanes one way: a 21 m unit gets stuck in the side streets
MC.SEMI_OFF_S = 15         -- on a smaller one this long (not a ramp), unseen: sent elsewhere ...
MC.SEMI_MOVE_S = 10        -- ... again this long after ...
MC.SEMI_MOVES = 3          -- ... this many times, then taken away until the player is on a bigger road
MC.SEMI_GO_MS2 = 2         -- ... and on from there this softly
MC.SEMI_LAUNCH = softPush(MC.SEMI_PUSH_MS, MC.SEMI_PUSH_S, MC.SEMI_GO_MS2)
-- Pure: the configuration to spawn, exists(path) -> bool. -> name | nil (no hwTraffic, or one without the semi)
function MC.semiConfig(exists)
  local function has(f)
    local ok, r = pcall(exists, MC.SEMI_DIR .. f)
    return ok and r and true or false
  end
  if has('hwt_articulated_dv.pc') and has('hwt_dryvan.dae') then return 'hwt_articulated_dv' end
  if has('hwt_articulated.pc') then return 'hwt_articulated' end
  return nil
end
-- Pure: a road for one (e: the road graph's edge)?
function MC.semiRoad(e)
  if type(e) ~= 'table' then return false end
  if (tonumber(e.speedLimit) or 0) >= MC.SEMI_ROAD_MS then return true end
  return e.oneWay and type(e.lanes) == 'string' and #e.lanes >= 2 or false
end
-- Pure: which kind to spawn next: 'semi' | 'car' | nil. nCar, nSemi on the road, wantCar, wantSemi at most, rnd() -> [0, 1)
function MC.nextKind(nCar, wantCar, nSemi, wantSemi, rnd)
  local car, semi = nCar < wantCar, nSemi < wantSemi
  if car and semi then return (nSemi / wantSemi < nCar / wantCar or (nSemi == nCar and rnd() < 0.5)) and 'semi' or 'car' end
  return semi and 'semi' or car and 'car' or nil
end
-- What a mod car's entry (modCars.ids[id]) gets at once, for the cars put down behind it
function MC.pushMax(m) return type(m) == 'table' and m.semi and MC.SEMI_PUSH_MS or MC.PUSH_MAX_MS end
MC.PUSHED_MS = 5           -- a mod car this fast after its respawn has had its push
function MC.launchCode(m)
  if not m then return MC.SOFT_LAUNCH end
  return type(m) == 'table' and m.semi and MC.SEMI_LAUNCH or MC.NO_LAUNCH
end
-- Long vehicles: a position is one point (the semi's just behind its nose, its tail 18 m behind that), and every distance
-- here is measured to it. A vehicle this long gets points down its body every TAIL_STEP_M (trafficDriverStyles othersIn).
MC.LONG_M = 15
MC.TAIL_STEP_M = 6
MC.NOSE_M = 2.5            -- (its position this far behind its nose)
-- Pure: how far its tail is behind its position (0: a car, a bus). len: its length
function MC.tail(model, len)
  len = tonumber(len) or 0
  return model == MC.SEMI_MODEL and len >= MC.LONG_M and len - MC.NOSE_M or 0
end
-- Both taken out again (the car given back to the game or over to hwTraffic, the styles switched off or unloaded):
-- thrusters.applyVelocity and beamngEarth_spawnMotion as they were before, no push cap left, the gear helper
-- (launchGear.lua), the mod car's push on (modPush.lua), the warm engine (warmEngine.lua) and the power at speed (topSpeed.lua) unloaded.
MC.UNPATCH = 'if _tdsSoftPush2 and thrusters then thrusters.applyVelocity = _tdsSoftPush2 end _tdsSoftPush2 = nil '
  .. 'if _tdsSpawnMotion0 ~= nil then beamngEarth_spawnMotion = _tdsSpawnMotion0 or nil _tdsSpawnMotion0 = nil end '
  .. '_tdsPushCap = nil '
  .. 'if beamngEarth_trafficstyles_launchGear and extensions and extensions.unload then pcall(extensions.unload, "beamngEarth_trafficstyles_launchGear") end '
  .. 'if beamngEarth_trafficstyles_warmEngine and extensions and extensions.unload then pcall(extensions.unload, "beamngEarth_trafficstyles_warmEngine") end '
  .. 'if beamngEarth_trafficstyles_modPush and extensions and extensions.unload then pcall(extensions.unload, "beamngEarth_trafficstyles_modPush") end '
  .. 'if beamngEarth_trafficstyles_topSpeed and extensions and extensions.unload then pcall(extensions.unload, "beamngEarth_trafficstyles_topSpeed") end'
-- (should one break all the same:) a mod car standing still STUCK_S (active, its own driving, no car within STUCK_AHEAD_M ahead, no junction near) is
-- broken all the same: taken away like a respawn, seen or not (standing in the lane, it was run into, the player too).
MC.STUCK_S = 12
MC.BUMP_STUCK_S = 3        -- (after a bump right after its (re)spawn: trafficDriverStyles M._stuckAfter)
MC.BUMP_KEEP_S = 30
MC.STUCK_AHEAD_M = 40
MC.STUCK_MS = 1
MC.HW_MOVES = 3          -- landed on one of hwTraffic's highways, unseen: sent elsewhere at most this many times ...
MC.HW_MOVE_S = 2         -- ... this long apart (then left to it: it parks the car, hwcompat.lua)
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
-- A mod car stuck (the stuck check) with BROKEN_DMG damage or more is one broken at its spawn: an Alfa Giulia build came
-- out of every spawn and every respawn with ~12,900 damage, drove a second on its launch speed and stood in its lane, the
-- traffic queued behind it ("why did they all stop", in game 2026-12-13). Its respawns are teleports, no new crash: only
-- the first spawn was counted. Counted with the crashes at spawn (BAD_AFTER).
MC.BROKEN_DMG = 1000
MC.HIT_KEEP_S = 300        -- (not after a real crash of its own this long ago or less: a DC5 that hit a car at 120 km/h)
function MC.brokenStuck(damage) return (tonumber(damage) or 0) >= MC.BROKEN_DMG end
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

-- hasFiles(key) (optional): the model's own files there? The player's saved configurations stay in the user folder
-- when the mod is gone (vehicles/talent/dolboeb.pc, its mod removed): the game still lists "talent" as a car, and the
-- spawn came to nothing, the next mod car held up for a minute (2026-12-04).
function MC.candidates(models, getModel, hasFiles)
  local list = {}
  for key, m in pairs(models or {}) do
    local typ = lower(m.Type)
    local okF, has = true, true
    if hasFiles then okF, has = pcall(hasFiles, key) end
    if not MC.official(m) and (typ == 'car' or typ == 'truck') and okF and has then
      local ok, md = pcall(getModel, key)
      local configs = ok and type(md) == 'table' and md.configs or nil
      for ck, c in pairs(configs or {}) do
        local ct = type(c) == 'table' and lower(c.Type) or 'none'
        -- (not the player's own saved configurations, Source "Custom": test builds such as "test handling". Config Type
        -- "Custom" is not that: the mods' own tuned builds have it too)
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

-- BeamNG.Earth's adaptive traffic amount (its setting "Adaptive traffic amount", off by default): the game's active
-- cars follow the place, the player's full amount in a city, fewer in the suburbs and the country. The mod cars are
-- outside that amount (out of the traffic's pool), so in the country 2 game cars came with 3 mod cars. Now the most mod
-- cars go down by the same share: Earth's amount now (applied, else its target) of the player's own (base; a ceiling of
-- math.huge: the game's cars, numGame). Pure: (the window's most, navgraph.trafficStatus(), numGame) -> the most now
function MC.adaptiveMax(most, status, numGame)
  most = tonumber(most) or 0
  if type(status) ~= 'table' or not status.enabled or status.paused then return most end
  local base = tonumber(status.base)
  if base == math.huge then base = tonumber(numGame) end
  local amount = tonumber(status.applied) or tonumber(status.target)
  if not base or base <= 0 or base ~= base or not amount or amount ~= amount then return most end
  local share = math.max(0, math.min(1, amount / base))
  return math.floor(most * share + 0.5)
end

-- Earth's adaptive state now (nil: no BeamNG.Earth, or one without it)
function MC.adaptiveStatus()
  local ng = package.loaded['beamngEarth/navgraph']
  if type(ng) ~= 'table' or type(ng.trafficStatus) ~= 'function' then return nil end
  local ok, s = pcall(ng.trafficStatus)
  return ok and type(s) == 'table' and s or nil
end

return MC
