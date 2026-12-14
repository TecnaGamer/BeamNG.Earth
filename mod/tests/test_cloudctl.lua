-- luajit mod/tests/test_cloudctl.lua
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
dofile(dir .. '/stubs.lua')
local ffi = require('ffi')
local W = require('beamngEarth/weather')
local S = require('beamngEarth/settings')
local key = 'beamngEarth/cloudctl'
local path = '/temp/beamngearth_clouds_ctl'
local tmp = path .. '.tmp'
local file, writes, removes = nil, 0, 0
local tmpFile
local removeBusy, renameBusy, truncated = false, false, false
local normal, clouds, vr, gpu = 'Normal', 'Normal', false, 'Desktop GPU'

local open = io.open
io.open = function(p, mode)
  if p ~= path and p ~= tmp then return open(p, mode) end
  assert(mode == 'wb')
  if p == path then
    -- (only clear()'s busy-delete fallback opens the control file itself: an empty record)
    truncated = true
    file = ''
    return { write = function() error('control file written in place') end, close = function() return true end }
  end
  tmpFile = ''
  return {
    write = function(_, data) tmpFile = data; writes = writes + 1; return true end,
    close = function() return true end,
  }
end
FS = {
  fileExists = function(_, p) return (p == path and file ~= nil) or (p == tmp and tmpFile ~= nil) end,
  removeFile = function(_, p)
    if p == tmp then tmpFile = nil; return end
    assert(p == path)
    removes = removes + 1
    if not removeBusy then file = nil end
  end,
  renameFile = function(_, from, to)
    assert(from == tmp and to == path, 'renamed from the temp file in the same folder')
    if renameBusy then return -1 end
    file, tmpFile = tmpFile, nil
    return 0
  end,
}
settings = { getValue = function(key) return key == 'GraphicOverallQuality' and normal or clouds end }
OpenXR = { getEnable = function() return vr end }
Engine = { Platform = { getGPUInfo = function() return { name = gpu } end } }
beamngEarth_settings = S
core_environment = {}
function getCurrentLevelIdentifier() return 'beamng_earth' end

local function payload(h, d)
  T.check(file and #file == 32 and file:sub(1, 4) == 'BNC1', '32-byte v1 record')
  local words = ffi.new('uint32_t[8]')
  ffi.copy(words, file, 32)
  local values = ffi.cast('float*', words)
  T.check(words[1] == 3, 'only height and distance bits set')
  T.near(values[2], h, 1e-5, 'height from weather and preset')
  T.near(values[3], d, 1e-5, 'distance from preset')
  T.check(words[4] + words[5] + words[6] + words[7] == 0, 'other values unused')
end

W.onClientStartMission()
W.setMode('preset')
W.setPresetChoice('overcast')
W.onUpdate(W.GRACE_S + 0.5)
W.setCloudCtl(false)
T.check(package.loaded[key] == nil and writes == 0 and removes == 0, 'disabled by default, module stays lazy')
W.setCloudCtl('true')
T.check(package.loaded[key] == nil and writes == 0, 'only a boolean true opts in')
W.setCloudCtl(true)
T.check(package.loaded[key] ~= nil, 'flag loads module')
W.onUpdate(0.25)
payload(6, 65)
T.check(not truncated and tmpFile == nil, 'record renamed into place, never truncated in place')
local before = writes
W.onUpdate(0.25)
T.check(writes == before, 'identical record is not rewritten')
normal, clouds = 'High', 'High'
W.onUpdate(0.25)
payload(8, 85)
vr = true
W.onUpdate(0.25)
T.check(file == nil, 'VR clears control')
vr = false
normal = 'SteamDeck'
W.onUpdate(0.25)
T.check(file == nil, 'Steam Deck preset stays stock')
normal = 'Ultra'
W.onUpdate(0.25)
T.check(file == nil, 'Ultra stays stock')
normal = 'Normal'
clouds = 'Disabled'
W.onUpdate(0.25)
T.check(file == nil, 'disabled clouds stay stock')
clouds = 'Normal'
W.setPresetChoice('clear')
W.onUpdate(0.25)
T.check(file == nil, 'clear weather stays stock')
W.setPresetChoice('overcast')
W.onUpdate(0.25)
W.setMode('manual')
T.check(file == nil, 'manual mode clears control')
W.setMode('preset')
W.onUpdate(0.25)
W.setCloudCtl(false)
T.check(file == nil, 'CDN kill clears control')
before = writes
W.onUpdate(0.25)
T.check(writes == before, 'disabled remains idle')
W.setCloudCtl(true)
W.onUpdate(0.25)
W.onClientEndMission()
T.check(file == nil, 'level end clears control')

local C = require(key)
C.update(0.5)
payload(5.1, 65)
-- Windows refuses the rename (the launcher's poll has the old file open): the old record stays whole, no temp file
-- is left, and the next update tries again.
renameBusy = true
C.update(1)
payload(5.1, 65)
T.check(tmpFile == nil, 'temp file removed after a refused rename')
renameBusy = false
C.update(1)
payload(6, 65)
T.check(not truncated, 'retried rename lands the new record')
C.update(0/0)
T.check(file == nil, 'NaN clears control')
C.update(1)
removeBusy = true
C.clear()
T.check(file == '', 'truncate control if Windows deletion is busy')
removeBusy = false
package.loaded[key] = nil
gpu = 'AMD Custom GPU 0405'
require(key).update(1)
T.check(file == '', 'Steam Deck GPU stays stock even on Normal')
io.open = open
T.done('cloudctl')
