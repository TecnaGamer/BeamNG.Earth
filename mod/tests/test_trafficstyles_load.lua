-- luajit mod/tests/test_trafficstyles_load.lua  (settings.lua M.APPLY.trafficStyles: the styles' extension is loaded only
-- while the setting is on, and unloaded with its modules when it goes off)
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
dofile(dir .. '/stubs.lua')
local settings = require('beamngEarth/settings')
local NAME, MODULE = 'beamngEarth_trafficstyles', 'beamngEarth/trafficstyles/styles'

local log = {}
local real = rawget(_G, 'extensions')
rawset(_G, 'extensions', {
  load = function(n)
    log[#log + 1] = 'load ' .. n
    package.loaded[MODULE] = {}
    rawset(_G, n, { setEnabled = function(on) log[#log + 1] = 'set ' .. tostring(on) end })
  end,
  unload = function(n) log[#log + 1] = 'unload ' .. n rawset(_G, n, nil) end,
})
package.loaded[MODULE] = nil

T.check(settings.defaults().trafficStyles == false, 'off by default')
settings.APPLY.trafficStyles(settings.defaults().trafficStyles)
T.check(#log == 0 and rawget(_G, NAME) == nil and package.loaded[MODULE] == nil, 'off: nothing loaded')
settings.APPLY.trafficStyles(true)
T.check(table.concat(log, ',') == 'load ' .. NAME .. ',set true', 'on: loaded, then on')
settings.APPLY.trafficStyles(true)
T.check(#log == 3 and log[3] == 'set true', 'on again: not loaded twice')
settings.APPLY.trafficStyles(false)
T.check(log[4] == 'set false' and log[5] == 'unload ' .. NAME, 'off: put back first, then unloaded')
T.check(rawget(_G, NAME) == nil and package.loaded[MODULE] == nil, 'off: its modules forgotten')

-- the mod's start script does not load it either
local f = assert(io.open(dir .. '/../beamng_earth/scripts/beamng_earth/modScript.lua', 'rb'))
local text = f:read('*a')
f:close()
T.check(not text:find("setExtensionUnloadMode('" .. NAME, 1, true), 'modScript: not loaded at the start')

rawset(_G, 'extensions', real)
T.done('test_trafficstyles_load')
