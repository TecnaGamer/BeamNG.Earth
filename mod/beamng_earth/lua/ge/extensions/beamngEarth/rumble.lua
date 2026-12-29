-- Approximate longitudinal audio-tactile line markings on selected Australasian and US highway corridors.
-- The player vehicle's wheel contact points are sampled in its own VM and checked against the streamed road graph.
-- This is an audio cue only; it never changes tire, suspension or road physics.
local M = {}

M.ON = true
M.SAMPLE_S = 0.02
M.SENSOR_STALE_S = 0.35
M.SENSOR_START_TIMEOUT_S = 0.45
M.SENSOR_RETRY_DELAY_S = 0.5
M.SENSOR_MAX_ATTEMPTS = 4
M.MIN_SPEED_MS = 2.5
M.LINE_ENTER_M = 0.34
M.LINE_EXIT_M = 0.58
-- Road half-widths are inferred from OSM rather than painted-line geometry. Target a narrow band just
-- outside the inferred footprint so the cue follows the visible edge stripe instead of sounding inboard.
M.EDGE_LINE_OUTSET_M = 0.20
M.EDGE_LINE_ENTER_M = 0.20
M.EDGE_LINE_EXIT_M = 0.40
M.SWEEP_MIN_COS = 0.5             -- two samples' segments compare within 60 degrees of each other (either way round)
M.FADE_IN_S = 0.14
M.FADE_OUT_S = 0.22
M.CONTACT_HOLD_S = 0.12
M.SWEPT_HOLD_S = 0.18
M.SOUND_FILE = '/levels/beamng_earth/art/sound/rumble_strip.ogg'
M.VOLUME = 1.35
M.REFERENCE_DISTANCE_M = 1.8
M.MAX_DISTANCE_M = 8.0
M.SENSOR_ENABLE_COMMAND = 'if not beamngEarth_rumbleSensor then extensions.load("beamngEarth_rumbleSensor") end; if beamngEarth_rumbleSensor then beamngEarth_rumbleSensor.setEnabled(true) end'
M.SENSOR_DISABLE_COMMAND = 'if beamngEarth_rumbleSensor then beamngEarth_rumbleSensor.setEnabled(false); extensions.unload("beamngEarth_rumbleSensor") end'

local sample, sinceTick = 0, 0        -- the sampling clock's phase; the real time since the last processed tick
local sensorVehicleId, sensorVehicle = nil, nil
local wheelPositions, wheelPositionsAt = nil, nil
local lastProcessedAt, previousRoads, activeLines = nil, {}, {}
local emitters = {}
local warnedMissingSound, warnedEmitter, warnedSensor = false, false, false
local sensorStart = { started = false, inFlight = false, attempts = 0, retryAt = 0, deadline = 0 }

local function finite(n)
  return type(n) == 'number' and n == n and n ~= math.huge and n ~= -math.huge
end

-- Existing tests and callers may still want the broad vehicle-centre zones.
function M.hitZones(lateral, halfWidth, oneWay)
  local d = math.abs(tonumber(lateral) or math.huge)
  local w = tonumber(halfWidth) or 0
  return { centre = not oneWay and d <= 0.95,
    edge = w >= 2 and d >= math.max(1.2, w - 0.95) }
end

-- A wheel contact point is considered on a marking only when it is within the narrow painted/rumble band.
-- The caller uses a wider exit threshold than the enter threshold to avoid toggling on graph jitter.
function M.wheelLineAt(lateral, halfWidth, oneWay, tolerance, edgeTolerance)
  local signed, width = tonumber(lateral), tonumber(halfWidth)
  local tol = tonumber(tolerance) or M.LINE_ENTER_M
  local edgeTol = tonumber(edgeTolerance) or tol
  if not (finite(signed) and finite(width) and finite(tol) and finite(edgeTol)) or width < 2 or tol < 0 or edgeTol < 0 then return nil end
  local d = math.abs(signed)
  if not oneWay and d <= tol then return 'centre' end
  if math.abs(d - (width + M.EDGE_LINE_OUTSET_M)) <= edgeTol + 1e-6 then return 'edge' end
  return nil
end

function M.fadeGain(gain, touching, dt)
  local g, step = math.max(0, tonumber(gain) or 0), math.max(0, tonumber(dt) or 0)
  if touching then
    return M.FADE_IN_S <= 0 and 1 or math.min(1, g + step / M.FADE_IN_S)
  end
  return M.FADE_OUT_S <= 0 and 0 or math.max(0, g - step / M.FADE_OUT_S)
end

-- Shared retry state machine: the first accepted report, not a queued command, confirms startup.
function M.advanceSensorStart(state, now, send)
  if state.started then return false end
  if state.inFlight then
    if now < state.deadline then return false end
    state.inFlight = false
    state.retryAt = now + M.SENSOR_RETRY_DELAY_S
  end
  if state.attempts >= M.SENSOR_MAX_ATTEMPTS or now < state.retryAt then return false end
  state.attempts = state.attempts + 1
  local ok, queued = pcall(send)
  if ok and queued ~= false then
    state.inFlight = true
    state.deadline = now + M.SENSOR_START_TIMEOUT_S
  else
    state.retryAt = now + M.SENSOR_RETRY_DELAY_S
  end
  return ok and queued ~= false
end

function M.confirmSensorStart(state)
  state.started, state.inFlight, state.attempts, state.retryAt = true, false, 0, 0
end

-- Invoked by the vehicle-VM sensor. Reject messages from a replaced/old player vehicle.
function M.receiveWheelPositions(id, positions)
  if tonumber(id) ~= tonumber(sensorVehicleId) or type(positions) ~= 'table' then return false end
  local result = {}
  for _, p in ipairs(positions) do
    if type(p) == 'table' then
      local index, x, y, z = tonumber(p.index), tonumber(p.x), tonumber(p.y), tonumber(p.z)
      if finite(index) and index >= 1 and index % 1 == 0 and finite(x) and finite(y) and finite(z) then
        result[index] = { x = x, y = y, z = z }
      end
    end
  end
  wheelPositions, wheelPositionsAt = result, os.clockhp()
  M.confirmSensorStart(sensorStart)
  return true
end

local function queueSensor(vehicle, command)
  local ok, result = pcall(function() return vehicle:queueLuaCommand(command) end)
  if (not ok or result == false) and not warnedSensor then
    log('W', 'beamngEarth', 'could not start the player-vehicle rumble sensor')
    warnedSensor = true
  end
  return ok and result ~= false
end

local function disarmSensor()
  if sensorVehicle and sensorVehicleId then queueSensor(sensorVehicle, M.SENSOR_DISABLE_COMMAND) end
  sensorVehicleId, sensorVehicle = nil, nil
  wheelPositions, wheelPositionsAt, lastProcessedAt = nil, nil, nil
  previousRoads, activeLines = {}, {}
  sensorStart.started, sensorStart.inFlight, sensorStart.attempts, sensorStart.retryAt = false, false, 0, 0
end

local function ensureSensor(vehicle, now)
  local ok, id = pcall(function() return vehicle:getID() end)
  id = ok and tonumber(id) or nil
  if not id then return false end
  if id ~= sensorVehicleId then
    disarmSensor()
    sensorVehicleId, sensorVehicle = id, vehicle
  end
  if sensorStart.started and wheelPositionsAt and now - wheelPositionsAt > M.SENSOR_STALE_S then
    sensorStart.started, sensorStart.inFlight, sensorStart.attempts = false, false, 0
    sensorStart.retryAt = now + M.SENSOR_RETRY_DELAY_S
    wheelPositions, wheelPositionsAt, lastProcessedAt = nil, nil, nil
    previousRoads, activeLines = {}, {}
  end
  M.advanceSensorStart(sensorStart, now, function() return queueSensor(vehicle, M.SENSOR_ENABLE_COMMAND) end)
  return true
end

local function emitterPosition(object, pos)
  if object and object.setPosition then pcall(object.setPosition, object, vec3(pos.x, pos.y, pos.z)) end
end

local function setGain(state, gain)
  state.gain = gain
  if state.object and state.object.setVolumePitchCT then
    pcall(state.object.setVolumePitchCT, state.object, M.VOLUME * gain, 1, 0, 0)
  end
end

local function deleteEmitter(index)
  local state = emitters[index]
  if not state then return end
  if state.object then
    if state.object.stop then pcall(state.object.stop, state.object) end
    if simObjectExists(state.object) then pcall(state.object.delete, state.object) end
  end
  emitters[index] = nil
end

local function newEmitter(index, pos)
  if not (FS and FS.fileExists and FS:fileExists(M.SOUND_FILE)) then
    if not warnedMissingSound then
      log('W', 'beamngEarth', 'rumble-strip field recording is not available: ' .. M.SOUND_FILE)
      warnedMissingSound = true
    end
    return nil
  end
  local ok, object = pcall(function()
    local e = Sim.upcast(createObject('SFXEmitter'))
    if not e then return nil end
    e:setField('fileName', 0, M.SOUND_FILE)
    e:setField('playOnAdd', 0, '0')
    e:setField('is3D', 0, '1')
    e:setField('isLooping', 0, '1')
    e:setField('isStreaming', 0, '0')
    e:setField('volume', 0, '0')
    -- Put file-based audio on BeamNG's Environment channel; without a description SFXEmitter falls back to Master.
    e:setField('description', 0, 'AudioEnvironment')
    e:setField('sourceGroup', 0, 'AudioChannelEnvironment')
    e:setField('referenceDistance', 0, tostring(M.REFERENCE_DISTANCE_M))
    e:setField('maxDistance', 0, tostring(M.MAX_DISTANCE_M))
    e:setField('fadeInTime', 0, tostring(M.FADE_IN_S))
    e:setField('fadeOutTime', 0, tostring(M.FADE_OUT_S))
    e.canSave = false
    e:registerObject('bngEarthRumbleTyre' .. tostring(index) .. '_' .. tostring(os.clockhp()))
    emitterPosition(e, pos)
    e:play()
    return e
  end)
  if ok and object then return { object = object, gain = 0 } end
  if not warnedEmitter then
    log('W', 'beamngEarth', 'could not create positional rumble emitter: ' .. tostring(object))
    warnedEmitter = true
  end
  return nil
end

local function advanceEmitters(dt, contacts, now)
  for index, contact in pairs(contacts) do
    local state = emitters[index]
    if not state then
      state = newEmitter(index, contact.pos)
      if state then emitters[index] = state end
    end
    if state then
      emitterPosition(state.object, contact.pos)
      local hold = contact.swept and M.SWEPT_HOLD_S or M.CONTACT_HOLD_S
      state.holdUntil = math.max(state.holdUntil or 0, now + hold)
      setGain(state, M.fadeGain(state.gain, true, dt))
    end
  end
  for index, state in pairs(emitters) do
    if not contacts[index] then
      if now < (state.holdUntil or 0) then
        setGain(state, M.fadeGain(state.gain, true, dt))
      else
        setGain(state, M.fadeGain(state.gain, false, dt))
        if state.gain <= 0 then deleteEmitter(index) end
      end
    end
  end
end

local function lerpPosition(a, b, t)
  return { x = a.x + (b.x - a.x) * t, y = a.y + (b.y - a.y) * t, z = a.z + (b.z - a.z) * t }
end

-- Find a line crossed between two off-strip sensor samples. Returning the interpolated contact position
-- keeps the short swept cue anchored to the crossing instead of the later, already-off-line sample.
function M.sweptWheelContact(previousPos, previousRoad, currentPos, currentRoad)
  if type(previousPos) ~= 'table' or type(currentPos) ~= 'table'
      or type(previousRoad) ~= 'table' or type(currentRoad) ~= 'table' then return nil end
  local a, b = tonumber(previousRoad.lateral), tonumber(currentRoad.lateral)
  local wa, wb = tonumber(previousRoad.halfWidth), tonumber(currentRoad.halfWidth)
  if not (finite(a) and finite(b) and finite(wa) and finite(wb) and wa >= 2 and wb >= 2) then return nil end

  -- The sideways offset is signed by its segment's own direction, and the next segment may run the opposite way: a
  -- tyre keeping to its lane then goes from -1.8 to +1.8. The directions are compared first; between roads that meet
  -- at a wide angle the offsets do not compare at all.
  if finite(previousRoad.dx) and finite(previousRoad.dy) and finite(currentRoad.dx) and finite(currentRoad.dy) then
    local along = previousRoad.dx * currentRoad.dx + previousRoad.dy * currentRoad.dy
    if math.abs(along) < M.SWEEP_MIN_COS then return nil end
    if along < 0 then b = -b end
  end

  if not previousRoad.oneWay and not currentRoad.oneWay
      and math.abs(a) > M.LINE_ENTER_M and math.abs(b) > M.LINE_ENTER_M and a * b < 0 then
    local t = -a / (b - a)
    return { line = 'centre', pos = lerpPosition(previousPos, currentPos, t), swept = true }
  end

  -- Only detect a single carriageway-edge crossing, not a diagonal traversal across a divided road.
  if previousRoad.oneWay == currentRoad.oneWay and a * b > 0 then
    local da = math.abs(a) - (wa + M.EDGE_LINE_OUTSET_M)
    local db = math.abs(b) - (wb + M.EDGE_LINE_OUTSET_M)
    if math.abs(da) > M.EDGE_LINE_ENTER_M and math.abs(db) > M.EDGE_LINE_ENTER_M and da * db < 0 then
      local t = -da / (db - da)
      return { line = 'edge', pos = lerpPosition(previousPos, currentPos, t), swept = true }
    end
  end
  return nil
end

-- The exact per-sample decision used by update(): prefer measured contact, then recover a fast swept crossing.
function M.contactForSample(previousPos, previousRoad, currentPos, currentRoad, activeLine)
  if type(currentRoad) ~= 'table' then return nil end
  local tolerance = activeLine and M.LINE_EXIT_M or M.LINE_ENTER_M
  local edgeTolerance = activeLine == 'edge' and M.EDGE_LINE_EXIT_M or M.EDGE_LINE_ENTER_M
  local line = M.wheelLineAt(currentRoad.lateral, currentRoad.halfWidth, currentRoad.oneWay,
    tolerance, edgeTolerance)
  if line then return { line = line, pos = currentPos, swept = false } end
  return M.sweptWheelContact(previousPos, previousRoad, currentPos, currentRoad)
end

function M.setEnabled(on)
  M.ON = on == true
  if not M.ON then
    disarmSensor()
    activeLines = {}
  end
end

-- The player-vehicle VM reports each wheel's ground contact point; this side maps each tyre independently.
function M.update(dtReal, graph, running)
  local dt = math.max(0, tonumber(dtReal) or 0)
  sample, sinceTick = sample + dt, sinceTick + dt
  if sample < M.SAMPLE_S then return end
  sample = sample % M.SAMPLE_S
  -- (the fades get all the time since the last tick that got here, not only this frame's: at 144 fps every third
  -- frame does, and they ran nearly three times too slow)
  dt, sinceTick = sinceTick, 0

  local now = os.clockhp()
  if not M.ON or running == false or not graph then
    disarmSensor()
    advanceEmitters(dt, {}, now)
    return
  end

  local vehicle = getPlayerVehicle and getPlayerVehicle(0)
  if not vehicle then
    disarmSensor()
    advanceEmitters(dt, {}, now)
    return
  end
  if not ensureSensor(vehicle, now) then
    advanceEmitters(dt, {}, now)
    return
  end

  local speed = 0
  local okSpeed = pcall(function() speed = vehicle:getVelocity():length() end)
  if not okSpeed or not finite(speed) or speed < M.MIN_SPEED_MS then
    activeLines = {}
    previousRoads = {}
    advanceEmitters(dt, {}, now)
    return
  end

  if not wheelPositions or not wheelPositionsAt or now - wheelPositionsAt > M.SENSOR_STALE_S then
    activeLines = {}
    previousRoads = {}
    advanceEmitters(dt, {}, now)
    return
  end

  if lastProcessedAt == wheelPositionsAt then
    advanceEmitters(dt, {}, now)
    return
  end

  local nav
  local okNav, result = pcall(require, 'beamngEarth/navgraph')
  if okNav then nav = result end
  local contacts = {}
  if nav and nav.rumbleLineAt then
    for index, pos in pairs(wheelPositions) do
      local okRoad, road = pcall(nav.rumbleLineAt, pos.x, pos.y, pos.z)
      local previous = previousRoads[index]
      local contact = okRoad and road and M.contactForSample(previous and previous.pos, previous and previous.road,
        pos, road, activeLines[index])
      if contact and not contact.swept then
        contacts[index] = contact
        activeLines[index] = contact.line
      else
        if contact then contacts[index] = contact end
        activeLines[index] = nil
      end
      if okRoad and road then previousRoads[index] = { pos = pos, road = road }
      else previousRoads[index] = nil end
    end
  end
  lastProcessedAt = wheelPositionsAt
  advanceEmitters(dt, contacts, now)
end

function M.reset()
  disarmSensor()
  sample, sinceTick = 0, 0
  for index in pairs(emitters) do deleteEmitter(index) end
  emitters = {}
end

return M
