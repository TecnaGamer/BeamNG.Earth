-- Traffic Driver Styles, in the car (a traffic car's own Lua): the right gear after a launch at speed.
-- A respawned car is pushed to road speed (BeamNG.Earth's launch, the mod's own: thrusters.applyVelocity) while its
-- gearbox stays in the gear it stood in, the first. The stock shift logic (vehicleController, arcade) then goes up one
-- gear at a time, and only while the car does not brake and the throttle holds steady: meanwhile the engine, far past
-- its revs, brakes the driven wheels. A VAZ 2106 pushed to ~87 km/h stayed in first, its rear stepped out and it
-- ended across the player's lane twice in 15 s (in game 2026-11-30 23:20; the mod cars' push has been capped at
-- 50 km/h since). So once the push is over (AFTER_S past its dt) the car is put straight into the highest gear that
-- keeps the engine within its band (pickGear) for the speed the gearbox now turns at: a manual one through the stock
-- controller (shiftToGearIndex: clutch in, gear, clutch out), an automatic one as the stock controller does it
-- (gearbox:setGearIndex). Only ever up: a car in that gear or higher already is left alone, and so are a dual-clutch,
-- CVT or sequential gearbox, an electric car, a car slower than MIN_MS and one not driven by the traffic AI. Only in
-- the arcade shifting (no synchro to grind; the controller works the clutch): see shift.
-- pickGear after BeamNG-Earth-Traffic-and-AutoDrive-Fixes (spawnMotion.lua M.pickGear),
-- Copyright (c) 2026 CodeWMLandfill, MIT licence.
local M = {}

M.AFTER_S = 0.15      -- after the push's own time
M.MIN_MS = 6          -- slower than this the car's own shifting is left to it
M.MIN_AV = 170        -- the engine band (rad/s, ~1620-4200 rpm) ...
M.MAX_AV = 440
M.MAX_SHARE = 0.8     -- ... at most this share of the engine's top revs

M.shifts, M.skipped, M.last = 0, 0, nil

-- Pure: the highest forward gear (1..) whose engine speed (outputAV x ratio) is within [minAV, maxAV], else the one
-- nearest to that band; nil without a forward gear or with the gearbox standing.
function M.pickGear(gearRatios, outputAV, minAV, maxAV)
  outputAV = math.abs(tonumber(outputAV) or 0)
  if type(gearRatios) ~= 'table' or outputAV <= 0 then return nil end
  if maxAV < minAV then minAV, maxAV = maxAV, minAV end
  local best, bestDist
  local i = 1
  while gearRatios[i] ~= nil do
    local r = tonumber(gearRatios[i])
    if r and r > 0 then
      local av = outputAV * r
      local dist = av < minAV and minAV - av or av > maxAV and av - maxAV or 0
      if not best or dist < bestDist - 1e-6 or (math.abs(dist - bestDist) <= 1e-6 and i > best) then
        best, bestDist = i, dist
      end
    end
    i = i + 1
  end
  return best
end

local function gearbox()
  if not powertrain then return nil end
  local gb = type(powertrain.getDevice) == 'function' and powertrain.getDevice('gearbox') or nil
  if type(gb) == 'table' and gb.gearRatios then return gb end
  if type(powertrain.getDevicesByType) ~= 'function' then return nil end
  for _, kind in ipairs({ 'automaticGearbox', 'manualGearbox', 'dctGearbox', 'cvtGearbox', 'sequentialGearbox' }) do
    local l = powertrain.getDevicesByType(kind)
    if type(l) == 'table' and type(l[1]) == 'table' then return l[1] end
  end
end

local function engine()
  local e = powertrain and type(powertrain.getDevice) == 'function' and powertrain.getDevice('mainEngine') or nil
  return type(e) == 'table' and e or nil
end

local function forwardSpeed()
  local d, v = obj:getDirectionVector(), obj:getVelocity()
  return d.x * v.x + d.y * v.y + d.z * v.z
end

-- The car into the gear for its speed now: the gear it went to, or nil and why not
function M.shift()
  if ai and ai.mode ~= 'traffic' then return nil, 'ai ' .. tostring(ai and ai.mode) end
  local mc = controller and controller.mainController
  if not mc then return nil, 'no controller' end
  -- only the arcade shifting: the realistic one syncs a gear through its synchro in the time since the clutch went in,
  -- a frame here: a manual Renault Symbol put from 1st into 4th ground its synchro (29 % worn) and fell out into
  -- neutral, driving on at full throttle (in game 2026-12-05 23:45). The stock AI puts the gearbox in arcade when it
  -- starts driving (ai.lua setMode), but a mod car came back from its respawns in the player's realistic mode with the
  -- AI still on: put back as the AI does, the gear on the next try.
  if mc.gearboxBehavior ~= 'arcade' then
    if type(mc.setGearboxMode) ~= 'function' then return nil, 'not arcade' end
    pcall(mc.setGearboxMode, 'arcade')
    M.toArcade = (M.toArcade or 0) + 1
    return nil, 'to arcade'
  end
  if forwardSpeed() < M.MIN_MS then return nil, 'slow' end
  local gb = gearbox()
  if not gb then return nil, 'no gearbox' end
  if gb.type ~= 'manualGearbox' and gb.type ~= 'automaticGearbox' then return nil, tostring(gb.type) end
  local now = tonumber(gb.gearIndex) or 0
  if now < 0 then return nil, 'reverse' end
  local maxAV = M.MAX_AV
  local e = engine()
  if e and tonumber(e.maxAV) and e.maxAV > 0 then maxAV = math.min(maxAV, M.MAX_SHARE * e.maxAV) end
  local want = M.pickGear(gb.gearRatios, gb.outputAV1, M.MIN_AV, maxAV)
  if not want then return nil, 'no gear' end
  if want <= now then return nil, 'in gear' end
  local ok
  if gb.type == 'manualGearbox' then
    if type(mc.shiftToGearIndex) ~= 'function' then return nil, 'no controller' end
    ok = pcall(mc.shiftToGearIndex, want)
  else
    ok = type(gb.setGearIndex) == 'function' and pcall(gb.setGearIndex, gb, want, 0)
  end
  if not ok then return nil, 'failed' end
  M.last = string.format('%s %d -> %d at %.1f m/s', gb.type, now, want, forwardSpeed())
  return want, now
end

-- The traffic AI's gearbox kept in the arcade shifting, its worn synchros mended. The stock AI puts the gearbox in
-- arcade when it starts driving, but switched off (ai.setMode 'disabled', as around this mod's respawns) it gives the
-- gearbox back the mode it had, which on a freshly spawned car is the player's own default: realistic. A manual car
-- driven by the AI in realistic shifting grinds its synchros on every shift; at 100 % wear the game takes that gear
-- away (its ratio set to 0: neutral in gear). A manual Honda Integra (DC5) in traffic crept along with its 5th synchro
-- at 100 %, the engine on the rev limiter (in game 2026-12-06 01:55). So while the traffic AI drives: back into arcade
-- (as the AI itself does), and a forward gear worn past MEND_WEAR given back its own ratio and synchro (as a reset
-- does, gear by gear). Checked every WATCH_S.
M.WATCH_S = 0.5
M.MEND_WEAR = 0.5
M.mended, M.toArcade = 0, 0
local watchIn = 0

local function tellGE(what, a, b)
  if obj and type(obj.queueGameEngineLua) == 'function' then
    obj:queueGameEngineLua(string.format('if beamngEarth_trafficstyles and beamngEarth_trafficstyles.onGearbox then beamngEarth_trafficstyles.onGearbox(%d, %q, %s, %s) end',
      tonumber(objectId) or 0, what, tostring(a), tostring(b)))
  end
end

-- Mend the gearbox's worn synchros (forward gears only): the gears mended, or 0
function M.mend(gb)
  if type(gb) ~= 'table' or type(gb.synchroWear) ~= 'table' or type(gb.initialGearRatios) ~= 'table' or type(gb.gearRatios) ~= 'table' then return 0 end
  local n = 0
  for i, ratio in pairs(gb.initialGearRatios) do
    local wear = tonumber(gb.synchroWear[i]) or 0
    if type(i) == 'number' and i > 0 and (wear >= M.MEND_WEAR or (gb.gearRatios[i] == 0 and ratio ~= 0)) then
      gb.gearRatios[i] = ratio
      gb.synchroWear[i] = 0
      if type(gb.previouslyReportedSynchroWear) == 'table' then gb.previouslyReportedSynchroWear[i] = 0 end
      if gb.gearIndex == i then
        gb.gearRatio = ratio
        local t = tonumber(gb.maxExpectedInputTorque)
        if t and ratio ~= 0 then gb.invMaxExpectedOutputTorque = 1 / (t * ratio) end
        if powertrain and type(powertrain.calculateTreeInertia) == 'function' then pcall(powertrain.calculateTreeInertia) end
      end
      n = n + 1
    end
  end
  return n
end

-- One look: arcade back, synchros mended (only while the traffic AI drives)
function M.watch()
  if not (ai and ai.mode == 'traffic') then return nil end
  local mc = controller and controller.mainController
  local did
  if mc and mc.gearboxBehavior ~= nil and mc.gearboxBehavior ~= 'arcade' and type(mc.setGearboxMode) == 'function' then
    local was = mc.gearboxBehavior
    if pcall(mc.setGearboxMode, 'arcade') then
      M.toArcade = M.toArcade + 1
      did = 'arcade'
      tellGE('arcade', string.format('%q', tostring(was)), 'nil')
    end
  end
  local gb = gearbox()
  if gb and gb.type == 'manualGearbox' then
    local n = M.mend(gb)
    if n > 0 then
      M.mended = M.mended + n
      did = did and (did .. '+mend') or 'mend'
      tellGE('mend', n, tonumber(gb.gearIndex) or 'nil')
    end
  end
  return did
end

local due, retried
M.RETRY_S = 0.1       -- put back into arcade: the gear this long after
-- A push of dt s was just started (the mod's thrusters.applyVelocity wrapper): the gear once it is over
function M.arm(dt)
  due, retried = (tonumber(dt) or 0) + M.AFTER_S, false
end

function M.updateGFX(dt)
  watchIn = math.min(watchIn, M.WATCH_S) - (dt or 0)
  if watchIn <= 0 then
    watchIn = M.WATCH_S
    pcall(M.watch)
  end
  if not due then return end
  due = due - (dt or 0)
  if due > 0 then return end
  due = nil
  local ok, to, why = pcall(M.shift)
  if ok and to then M.shifts = M.shifts + 1 return end
  if ok and why == 'to arcade' and not retried then due, retried = M.RETRY_S, true return end
  M.skipped = M.skipped + 1
  M.why = ok and why or 'error'
end

return M
