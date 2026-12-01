-- Loaded by weather.lua when the companion's cdn.json radar.clouds flag is true.
-- Phase A changes height and draw distance for the Normal and High graphics presets.
local ffi = require('ffi')
local M = {}
local path = '/temp/beamngearth_clouds_ctl'
local written
local isDeck
local record = ffi.new('union { uint32_t words[8]; float values[8]; }')
record.words[0] = 0x31434e42 -- BNC1 on x86-64
record.words[1] = 3          -- only layer height and max distance

local presets = { Normal = {6, 65}, High = {8, 85} }

function M.clear()
  if written == nil then return end
  FS:removeFile(path)
  if FS:fileExists(path) then
    -- A Windows reader may have the file open. An empty record releases the settings too.
    local f = io.open(path, 'wb')
    if not f then return end
    f:close()
  end
  written = nil
end

function M.pendingClear() return written ~= nil end

function M.update(deck)
  local gfx = rawget(_G, 'settings')
  local preset = gfx and presets[gfx.getValue('GraphicOverallQuality')]
  local quality = gfx and gfx.getValue('GraphicCloudsQuality')
  local cloudQuality = quality == 'Normal' or quality == 'High'
  local xr = rawget(_G, 'OpenXR')
  local platform = Engine and Engine.Platform
  local mod = rawget(_G, 'beamngEarth_settings')
  -- The Deck stays stock even if the player selects a desktop preset. Reuse the mod's GPU identification.
  if not preset or not cloudQuality or type(deck) ~= 'number' or deck ~= deck or deck <= 0 or deck == math.huge
    or (xr and xr.getEnable and xr.getEnable()) or not (platform and platform.getGPUInfo and mod and mod.detectQuality) then
    M.clear()
    return
  end
  if isDeck == nil then
    local gpu = platform.getGPUInfo()
    if type(gpu) ~= 'table' or type(gpu.name) ~= 'string' or gpu.name == '' then
      M.clear()
      return
    end
    local _, hardware = mod.detectQuality(gpu)
    isDeck = hardware == 'Steam Deck'
  end
  if isDeck then M.clear(); return end

  record.values[2] = 4.2 + (preset[1] - 4.2) * math.min(1, deck)
  record.values[3] = preset[2]
  local data = ffi.string(record, 32)
  if data == written then return end
  local f = io.open(path, 'wb')
  if not f then return end
  local ok = f:write(data)
  local closed = f:close()
  written = ok and closed and data or false
end

return M
