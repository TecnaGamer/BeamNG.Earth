-- Approximate longitudinal audio-tactile line markings on selected Australasian and US highway corridors.
-- The player vehicle's wheel contact points are sampled in its own VM and checked against the streamed road graph.
-- This is an audio cue only; it never changes tire, suspension or road physics.
local M = {}

M.ON = true
M.SAMPLE_S = 0.02
-- The cost: one road lookup every PROBE_S at the car while no strip road is near, and nothing else (the vehicle's
-- sensor is stopped). Near one the sensor runs, and all tyres together look up at most one road every LOOKUP_S: each
-- keeps its segment for SEGMENT_S or to the segment's end, and its offset is worked out from that in between.
M.PROBE_S = 0.25
M.PROBE_MARGIN_M = 12              -- the car this far beyond a strip road's edge still counts as near it
M.NEAR_HOLD_S = 1.0                -- the sensor runs on this long after the last strip road
M.LOOKUP_S = 0.05
M.SEGMENT_S = 0.25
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
M.SENSOR_PAUSE_COMMAND = 'if beamngEarth_rumbleSensor then beamngEarth_rumbleSensor.setEnabled(false) end'
M.SENSOR_DISABLE_COMMAND = 'if beamngEarth_rumbleSensor then beamngEarth_rumbleSensor.setEnabled(false); extensions.unload("beamngEarth_rumbleSensor") end'

local sample, sinceTick = 0, 0        -- the sampling clock's phase; the real time since the last processed tick
local sensorVehicleId, armed = nil, false     -- the car the sensor is loaded in (its id only); is it running
-- wheel index -> { x, y, z, serial = the report it was in; px, py, pz, prev = its place and road at the last processed
-- report; road = a spare road table; seg, segAt = the road segment looked up for it and when; line = the line it is on }
local tyres = {}
local serial, reportAt, processed = 0, nil, 0
local nearUntil, nextLookupAt, nextProbeAt = -math.huge, -math.huge, -math.huge
local lastGraph
local contacts, NONE = {}, {}
local emitters = {}
local warnedMissingSound, warnedEmitter, warnedSensor, warnedProbe = false, false, false, false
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

-- Invoked by the vehicle-VM sensor: index, x, y, z of each wheel in one flat list. Reject messages from a
-- replaced/old player vehicle, and those still on their way when the sensor was stopped.
function M.receiveWheelPositions(id, list)
  if not armed or tonumber(id) ~= sensorVehicleId or type(list) ~= 'table' then return false end
  serial = serial + 1
  for i = 1, #list - 3, 4 do
    local index, x, y, z = list[i], list[i + 1], list[i + 2], list[i + 3]
    if finite(index) and index >= 1 and index % 1 == 0 and finite(x) and finite(y) and finite(z) then
      local tyre = tyres[index]
      if not tyre then
        tyre = {}
        tyres[index] = tyre
      end
      tyre.x, tyre.y, tyre.z, tyre.serial = x, y, z, serial
    end
  end
  reportAt = os.clockhp()
  M.confirmSensorStart(sensorStart)
  return true
end

-- The car is looked up each time: it may have been removed since (then there is nothing to send, and no warning).
local function queueSensor(id, command)
  local vehicle = id and getObjectByID and getObjectByID(id)
  if not vehicle then return false end
  local ok, result = pcall(function() return vehicle:queueLuaCommand(command) end)
  if (not ok or result == false) and not warnedSensor then
    log('W', 'beamngEarth', 'could not start the player-vehicle rumble sensor')
    warnedSensor = true
  end
  return ok and result ~= false
end

local function clear(t)
  for k in pairs(t) do t[k] = nil end
end

local function forgetReports()
  clear(tyres)
  reportAt, processed = nil, serial
end

-- Stops the sensor, which stays loaded for the next strip road; unload: takes it out of the vehicle.
local function disarmSensor(unload)
  if sensorVehicleId and (armed or unload) then
    queueSensor(sensorVehicleId, unload and M.SENSOR_DISABLE_COMMAND or M.SENSOR_PAUSE_COMMAND)
  end
  if unload then sensorVehicleId = nil end
  if not armed then return end
  armed, nearUntil = false, -math.huge
  forgetReports()
  sensorStart.started, sensorStart.inFlight, sensorStart.attempts, sensorStart.retryAt = false, false, 0, 0
end

local function ensureSensor(id, now)
  if id ~= sensorVehicleId then
    disarmSensor(true)
    sensorVehicleId = id
  end
  armed = true
  if sensorStart.started and reportAt and now - reportAt > M.SENSOR_STALE_S then
    sensorStart.started, sensorStart.inFlight, sensorStart.attempts = false, false, 0
    sensorStart.retryAt = now + M.SENSOR_RETRY_DELAY_S
    forgetReports()
  end
  if not sensorStart.started then
    M.advanceSensorStart(sensorStart, now, function() return queueSensor(id, M.SENSOR_ENABLE_COMMAND) end)
  end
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

local function advanceEmitters(dt, touching, now)
  for index, contact in pairs(touching) do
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
    if not touching[index] then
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
-- out: a table to put a measured contact in (update() keeps one per tyre), or a new one.
function M.contactForSample(previousPos, previousRoad, currentPos, currentRoad, activeLine, out)
  if type(currentRoad) ~= 'table' then return nil end
  local tolerance = activeLine and M.LINE_EXIT_M or M.LINE_ENTER_M
  local edgeTolerance = activeLine == 'edge' and M.EDGE_LINE_EXIT_M or M.EDGE_LINE_ENTER_M
  local line = M.wheelLineAt(currentRoad.lateral, currentRoad.halfWidth, currentRoad.oneWay,
    tolerance, edgeTolerance)
  if line then
    out = out or {}
    out.line, out.pos, out.swept = line, currentPos, false
    return out
  end
  return M.sweptWheelContact(previousPos, previousRoad, currentPos, currentRoad)
end

-- Pure: the road at (x, y) from a kept segment (navgraph.rumbleLineAt), written into out; and how far (m) the point is
-- past the segment's ends (0: beside it). False when the point is off that road.
function M.roadOnSegment(seg, x, y, out)
  local rx, ry = x - seg.x0, y - seg.y0
  local along = rx * seg.dx + ry * seg.dy
  local lateral = seg.dx * ry - seg.dy * rx
  local past = math.max(0, -along, along - seg.len)
  local halfWidth = seg.r0 + (seg.r1 - seg.r0) * math.max(0, math.min(1, along / seg.len))
  out.lateral, out.halfWidth, out.oneWay, out.dx, out.dy = lateral, halfWidth, seg.oneWay, seg.dx, seg.dy
  return math.abs(lateral) <= math.max(3, halfWidth + 1.5), past
end

local probeRoad = {}
-- At most one road lookup, for the tyre that needs one most: past the end of its segment first, then the oldest. The
-- others past the end of theirs take the new segment too where they are beside it.
local function lookUp(nav, now)
  if now < nextLookupAt then return end
  local worst, most = nil, M.SEGMENT_S
  for _, tyre in pairs(tyres) do
    if tyre.serial == serial then
      local need = tyre.segAt and now - tyre.segAt or math.huge
      if tyre.seg then
        local _, past = M.roadOnSegment(tyre.seg, tyre.x, tyre.y, probeRoad)
        tyre.past = past
        if past > 0 then need = need + M.SEGMENT_S + past end
      end
      if need >= most then worst, most = tyre, need end
    end
  end
  if not worst then return end
  nextLookupAt = now + M.LOOKUP_S
  local ok, seg = pcall(nav.rumbleLineAt, worst.x, worst.y, worst.z)
  seg = ok and seg or nil
  worst.seg, worst.segAt = seg, now
  if not seg then return end
  nearUntil = now + M.NEAR_HOLD_S
  for _, tyre in pairs(tyres) do
    if tyre ~= worst and tyre.serial == serial and (not tyre.segAt or tyre.seg and tyre.past > 0) then
      local on, past = M.roadOnSegment(seg, tyre.x, tyre.y, probeRoad)
      if on and past == 0 then tyre.seg, tyre.segAt = seg, now end
    end
  end
end

local function updateContacts(nav, now)
  clear(contacts)
  lookUp(nav, now)
  for index, tyre in pairs(tyres) do
    local road = tyre.road or {}
    tyre.road = nil
    if tyre.serial == serial and tyre.seg and M.roadOnSegment(tyre.seg, tyre.x, tyre.y, road) then
      tyre.contact, tyre.last = tyre.contact or {}, tyre.last or {}
      local last = tyre.last
      local contact = M.contactForSample(last, tyre.prev, tyre, road, tyre.line, tyre.contact)
      contacts[index] = contact
      tyre.line = contact and not contact.swept and contact.line or nil
      last.x, last.y, last.z = tyre.x, tyre.y, tyre.z
      tyre.prev, tyre.road = road, tyre.prev
    else
      tyre.road, tyre.prev, tyre.line = tyre.prev or road, nil, nil
    end
  end
  processed = serial
end

function M.setEnabled(on)
  on = on == true
  if M.ON and not on then M.reset() end
  M.ON = on
end

-- Is the car driving near a road with strips? Looked up every PROBE_S unless a tyre's own lookup just told.
local function probe(vehicle, nav, now)
  if now < nextProbeAt or now < nextLookupAt then return end
  nextProbeAt = now + M.PROBE_S
  local speed = vehicle:getVelocity():length()
  if not finite(speed) or speed < M.MIN_SPEED_MS then
    nearUntil = -math.huge
    return
  end
  if nearUntil - now > M.NEAR_HOLD_S - M.PROBE_S then return end       -- (a tyre just found it)
  nextLookupAt = now + M.LOOKUP_S
  local p = vehicle:getPosition()
  if nav.rumbleLineAt(p.x, p.y, p.z, M.PROBE_MARGIN_M) then nearUntil = now + M.NEAR_HOLD_S end
end

-- The player-vehicle VM reports each wheel's ground contact point; this side maps each tyre independently.
function M.update(dtReal, graph, running)
  if not M.ON then return end
  local dt = math.max(0, tonumber(dtReal) or 0)
  sample, sinceTick = sample + dt, sinceTick + dt
  if sample < M.SAMPLE_S then return end
  sample = sample % M.SAMPLE_S
  -- (the fades get all the time since the last tick that got here, not only this frame's: at 144 fps every third
  -- frame does, and they ran nearly three times too slow)
  dt, sinceTick = sinceTick, 0

  local now = os.clockhp()
  if not armed and now < nextProbeAt and next(emitters) == nil then return end
  local vehicle = running ~= false and graph and getPlayerVehicle and getPlayerVehicle(0) or nil
  local id = vehicle and tonumber(vehicle:getID())
  if not id then
    disarmSensor()
    advanceEmitters(dt, NONE, now)
    return
  end
  if graph ~= lastGraph then      -- (new roads, or the origin moved: the kept segments and places are the old ones')
    lastGraph = graph
    clear(tyres)
    processed = serial
  end
  if armed and id ~= sensorVehicleId then disarmSensor(true) end

  local nav = require('beamngEarth/navgraph')
  local ok, err = pcall(probe, vehicle, nav, now)
  if not ok and not warnedProbe then
    log('W', 'beamngEarth', 'rumble strips, road lookup: ' .. tostring(err))
    warnedProbe = true
  end
  if now >= nearUntil then
    disarmSensor()
    advanceEmitters(dt, NONE, now)
    return
  end
  ensureSensor(id, now)
  if not reportAt or processed == serial then
    advanceEmitters(dt, NONE, now)
    return
  end
  updateContacts(nav, now)
  advanceEmitters(dt, contacts, now)
end

-- Everything stopped at once: the setting off, the level's end, the mod unloaded (the emitters loop on by themselves).
function M.reset()
  disarmSensor(true)
  sample, sinceTick, nearUntil, nextProbeAt, nextLookupAt = 0, 0, -math.huge, -math.huge, -math.huge
  lastGraph = nil
  for index in pairs(emitters) do deleteEmitter(index) end
end

return M
