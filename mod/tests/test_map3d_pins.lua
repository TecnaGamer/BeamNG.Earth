-- luajit mod/tests/test_map3d_pins.lua  (the 3D map's world pins: the clicked spot, the GPS destination and, tq250,
-- one numbered pin per stop of the route; nothing extra drawn while there are no stops)
local T = dofile((arg[0]:match('^(.*)[/\\]') or '.') .. '/testlib.lua')
dofile((arg[0]:match('^(.*)[/\\]') or '.') .. '/stubs.lua')
package.path = (arg[0]:match('^(.*)[/\\]') or '.') .. '/../beamng_earth/lua/ge/extensions/?.lua;' .. package.path

local status = nil
package.loaded['beamngEarth/gps'] = { status = function() return status end }
local m3 = require('beamngEarth/map3d')

function ColorF(r, g, b, a) return { r = r, g = g, b = b, a = a } end
function ColorI(r, g, b, a) return { r = r, g = g, b = b, a = a } end
function String(s) return tostring(s) end
core_camera = { getGlobalCameras = function() return { [m3.CAMERA] = { ground = 0 } } end,
  getPosition = function() return vec3(0, 0, 500) end }
be = { getSurfaceHeightBelow = function() return 10 end }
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

-- a destination only: its pin, no numbers
status = { lat = 40.1, lon = -105.1 }
m3._drawPins(anchor)
T.check(calls.cyl == 1 and calls.sph == 1 and #calls.text == 0, 'a destination only: one pin and no text')

-- stops: a pin and a number each, in order
reset()
status = { lat = 40.1, lon = -105.1, waypoints = { { lat = 40.01, lon = -105.01, name = 'A' }, { lat = 40.02, lon = -105.02, name = 'B' } } }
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

T.done()
