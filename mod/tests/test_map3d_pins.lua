-- luajit mod/tests/test_map3d_pins.lua  (the 3D map's world pins: the clicked spot, the GPS destination and, tq250,
-- one numbered pin per stop of the route; nothing extra drawn while there are no stops)
local T = dofile((arg[0]:match('^(.*)[/\\]') or '.') .. '/testlib.lua')
dofile((arg[0]:match('^(.*)[/\\]') or '.') .. '/stubs.lua')
package.path = (arg[0]:match('^(.*)[/\\]') or '.') .. '/../beamng_earth/lua/ge/extensions/?.lua;' .. package.path

local status, rev, statusCalls = nil, 1, 0
package.loaded['beamngEarth/gps'] = { status = function() statusCalls = statusCalls + 1 return status end,
  stopsRev = function() return rev end }
local clock = 0
os.clock = function() return clock end
local m3 = require('beamngEarth/map3d')

function ColorF(r, g, b, a) return { r = r, g = g, b = b, a = a } end
function ColorI(r, g, b, a) return { r = r, g = g, b = b, a = a } end
function String(s) return tostring(s) end
local camCalls = 0
core_camera = { getGlobalCameras = function() return { [m3.CAMERA] = { ground = 0 } } end,
  getPosition = function() camCalls = camCalls + 1 return vec3(0, 0, 500) end }
local queries = 0
be = { getSurfaceHeightBelow = function() queries = queries + 1 return 10 end }
local calls = { cyl = 0, sph = 0, text = {} }
local textFails = false
debugDrawer = {
  drawCylinder = function() calls.cyl = calls.cyl + 1 end,
  drawSphere = function() calls.sph = calls.sph + 1 end,
  drawTextAdvanced = function(_, pos, text)
    if textFails then error('no text') end
    calls.text[#calls.text + 1] = { pos = pos, text = text }
  end,
}
local anchor = { geodeticToEnu = function(_, lat, lon, h) return lon * 111320, lat * 111320, h end }
local function reset() calls.cyl, calls.sph, calls.text = 0, 0, {} end

-- no GPS: nothing drawn
m3.setMarker(nil)
status = nil
m3._drawPins(anchor)
T.check(calls.cyl == 0 and calls.sph == 0 and #calls.text == 0, 'no gps, no marker: nothing drawn')
-- tq266 (Codex v266f P3): the open map with no pins fetches no camera position, frame after frame
camCalls = 0
for _ = 1, 30 do m3._drawPins(anchor) end
T.check(camCalls == 0 and calls.cyl == 0, 'no pins, 30 frames: no camera fetch (' .. camCalls .. ')')

-- a destination only: its pin, no numbers
status = { lat = 40.1, lon = -105.1 }
rev = rev + 1
m3._drawPins(anchor)
T.check(calls.cyl == 1 and calls.sph == 1 and #calls.text == 0, 'a destination only: one pin and no text')
T.check(camCalls == 1, 'a pin appears: the camera fetched for its size')

-- stops: a pin and a number each, in order
reset()
status = { lat = 40.1, lon = -105.1, waypoints = { { lat = 40.01, lon = -105.01, name = 'A' }, { lat = 40.02, lon = -105.02, name = 'B' } } }
rev = rev + 1
m3._drawPins(anchor)
T.check(calls.cyl == 3 and calls.sph == 3, 'destination + 2 stops: three pins: ' .. calls.cyl)
T.check(#calls.text == 2 and calls.text[1].text == '1' and calls.text[2].text == '2', 'the stops are numbered 1 and 2 in order')
T.check(calls.text[1].pos.z > 10, 'the number floats above the ground')

-- the text call failing does not stop the pins (and is not retried every frame)
reset()
textFails = true
m3._drawPins(anchor)
T.check(calls.cyl == 3 and #calls.text == 0, 'a failing text call: the pins are still drawn')
textFails = false
reset()
m3._drawPins(anchor)
T.check(#calls.text == 0, 'text not retried after a failure')


-- tq257: the pins' places are found once per GPS state (gps.stopsRev), anchor or clicked spot, or every PIN_REFRESH_S;
-- 10 stops cost no surface query and no gps.status() per frame, only the drawing
do
  local wps = {}
  for k = 1, 10 do wps[k] = { lat = 40 + k * 0.01, lon = -105, name = 'S' .. k } end
  status, rev = { lat = 40.5, lon = -105, waypoints = wps }, rev + 1
  reset()
  queries, statusCalls = 0, 0
  for _ = 1, 60 do m3._drawPins(anchor) end
  T.check(queries == 11 and statusCalls == 1, '10 stops, 60 frames: 11 surface queries, one status (' .. queries .. ', '
    .. statusCalls .. ')')
  T.check(calls.cyl == 60 * 11 and calls.sph == 60 * 11, 'still drawn every frame')
  status, rev = { lat = 40.5, lon = -105, waypoints = { wps[2], wps[3] } }, rev + 1   -- (a stop passed)
  reset()
  queries = 0
  m3._drawPins(anchor)
  T.check(queries == 3 and calls.cyl == 3, 'a new GPS revision (a stop passed): placed again')
  queries = 0
  local other = { geodeticToEnu = anchor.geodeticToEnu }
  m3._drawPins(other)
  T.check(queries == 3, 'a new anchor: placed again')
  queries = 0
  m3.setMarker(41, -105)
  m3._drawPins(other)
  T.check(queries == 4, 'a clicked spot: placed again')
  queries = 0
  clock = clock + 1
  m3._drawPins(other)
  T.check(queries == 0, 'within PIN_REFRESH_S: nothing found again')
  clock = clock + m3.PIN_REFRESH_S
  m3._drawPins(other)
  T.check(queries == 4, 'after PIN_REFRESH_S: found again (the ground streamed in)')
  m3.setMarker(nil)
  status, rev = nil, rev + 1
  reset()
  camCalls = 0
  m3._drawPins(other)
  T.check(calls.cyl == 0, 'cleared: no pins')
  T.check(camCalls == 0, 'cleared: no camera fetch')
end

T.done()
