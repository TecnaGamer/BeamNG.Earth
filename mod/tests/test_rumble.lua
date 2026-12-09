-- luajit mod/tests/test_rumble.lua (rumble.lua: only actual carriageway edges/undivided centerlines are candidates)
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
dofile(dir .. '/stubs.lua')
local R = require('beamngEarth/rumble')

local twoWayMiddle = R.hitZones(0.4, 3.4, false)
T.check(twoWayMiddle.centre and not twoWayMiddle.edge, 'undivided centerline: near center stripe')
local twoWayLane = R.hitZones(1.7, 3.4, false)
T.check(not twoWayLane.centre and not twoWayLane.edge, 'normal lane position: no sound zone')
local twoWayEdge = R.hitZones(2.7, 3.4, false)
T.check(not twoWayEdge.centre and twoWayEdge.edge, 'outer edge line: candidate')
local dividedMiddle = R.hitZones(0.4, 6.0, true)
T.check(not dividedMiddle.centre and not dividedMiddle.edge, 'divided carriageway: no median/centerline sound')
local innerLaneDivider = R.hitZones(3.0, 6.0, true)
T.check(not innerLaneDivider.centre and not innerLaneDivider.edge, 'same-direction lane divider: ignored')
local freewayOuterEdge = R.hitZones(5.4, 6.0, true)
T.check(freewayOuterEdge.edge, 'outer freeway line: candidate')

-- Exercise the per-sample decision used by update(): both endpoints are off-strip, but the tyre crosses the
-- center line between samples. The returned cue is tagged swept and positioned at the interpolated crossing.
local beforePos, afterPos = { x = 0, y = 0, z = 0 }, { x = 10, y = 0, z = 0 }
local beforeRoad = { lateral = -0.8, halfWidth = 3.4, oneWay = false }
local afterRoad = { lateral = 0.9, halfWidth = 3.4, oneWay = false }
T.check(R.wheelLineAt(beforeRoad.lateral, beforeRoad.halfWidth, beforeRoad.oneWay) == nil
  and R.wheelLineAt(afterRoad.lateral, afterRoad.halfWidth, afterRoad.oneWay) == nil,
  'fast crossing fixture has off-strip endpoints')
local swept = R.contactForSample(beforePos, beforeRoad, afterPos, afterRoad, nil)
T.check(swept and swept.swept and swept.line == 'centre', 'update sample detects a swept center-line crossing')
if swept then T.near(swept.pos.x, 4.705882, 0.001, 'swept cue is placed at crossing point') end

local dividedSweep = R.contactForSample(beforePos,
  { lateral = -0.8, halfWidth = 6, oneWay = true }, afterPos,
  { lateral = 0.9, halfWidth = 6, oneWay = true }, nil)
T.check(dividedSweep == nil, 'divided carriageway center is not treated as a rumble strip')

-- The inferred OSM half-width approximates pavement, not the painted edge stripe. Keep edge activation just
-- outside it and ensure neither direct contact nor a swept sample triggers a metre inboard.
local edgeTarget = 3.8 + R.EDGE_LINE_OUTSET_M
T.check(R.wheelLineAt(edgeTarget, 3.8, false) == 'edge',
  'outer edge trigger follows painted line just outside inferred width')
T.check(R.wheelLineAt(2.8, 3.8, false) == nil, 'outer edge does not activate a metre inboard')
local edgeSweep = R.contactForSample({ x = 0, y = 0, z = 0 },
  { lateral = 3.7, halfWidth = 3.8, oneWay = false },
  { x = 10, y = 0, z = 0 },
  { lateral = 4.5, halfWidth = 3.8, oneWay = false }, nil)
T.check(edgeSweep and edgeSweep.swept and edgeSweep.line == 'edge',
  'outer edge crossing between off-strip samples is detected')
if edgeSweep then T.near(edgeSweep.pos.x, 3.75, 1e-6, 'edge cue interpolates at the outside trigger') end
T.check(R.contactForSample({ x = 0, y = 0, z = 0 },
  { lateral = 2.8, halfWidth = 3.8, oneWay = false },
  { x = 10, y = 0, z = 0 },
  { lateral = 3.0, halfWidth = 3.8, oneWay = false }, nil) == nil,
  'ordinary inboard travel does not create an outer-edge swept contact')

local state = { started = false, inFlight = false, attempts = 0, retryAt = 0, deadline = 0 }
local attempts = 0
local failedQueue = R.advanceSensorStart(state, 0, function() attempts = attempts + 1; return false end)
T.check(not failedQueue and attempts == 1 and state.retryAt == R.SENSOR_RETRY_DELAY_S,
  'failed sensor command is retried after bounded delay')
R.advanceSensorStart(state, R.SENSOR_RETRY_DELAY_S - 0.01, function() attempts = attempts + 1; return true end)
T.check(attempts == 1, 'sensor retry is not busy-looped before delay')
R.advanceSensorStart(state, R.SENSOR_RETRY_DELAY_S, function() attempts = attempts + 1; return true end)
T.check(state.inFlight and attempts == 2, 'sensor startup command is retried')
R.advanceSensorStart(state, state.deadline, function() attempts = attempts + 1; return true end)
T.check(attempts == 2 and state.retryAt == state.deadline + R.SENSOR_RETRY_DELAY_S,
  'missing first report schedules a bounded retry')
R.advanceSensorStart(state, state.retryAt, function() attempts = attempts + 1; return true end)
R.confirmSensorStart(state)
T.check(state.started and not state.inFlight and state.attempts == 0,
  'first valid sensor report confirms startup and resets retries')
T.check(not R.advanceSensorStart(state, state.retryAt + 1, function() attempts = attempts + 1; return true end),
  'confirmed sensor is not started repeatedly')

T.done('test_rumble')
