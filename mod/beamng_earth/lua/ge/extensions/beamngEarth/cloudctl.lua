-- Loaded by weather.lua when the companion's cdn.json radar.clouds flag is true.
-- Phase A changes height and draw distance for the Normal and High graphics presets.
local ffi = require('ffi')
local M = {}
local path = '/temp/beamngearth_clouds_ctl'
local tmpPath = path .. '.tmp'   -- same folder: the rename stays one file system operation
local written
local isDeck
local record = ffi.new('union { uint32_t words[8]; float values[8]; }')
record.words[0] = 0x31434e42 -- BNC1 on x86-64
record.words[1] = 3          -- only layer height and max distance

local presets = { Normal = {6, 65}, High = {8, 85} }

function M.clear()
  if written == nil then return end
  if FS:fileExists(tmpPath) then FS:removeFile(tmpPath) end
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
  written = M._replace(data) and data or false
end

-- The record written whole into a temp file and renamed over the control file, so a native poll never sees it short
-- (io.open 'wb' truncates first: a poll in between read a short file and restored stock for one poll).
-- FS:renameFile, not os.rename: the paths are the game's virtual ones (/temp/...), which only FS and io resolve.
-- It replaces an existing file, as the game's own atomic saves rely on (jsonWriteFile's atomicWrite, common/utils.lua).
-- Windows can refuse it while the launcher's poll has the old file open: then the old record stays in place (no gap,
-- never remove-then-rename) and the next update tries again (written = false).
function M._replace(data)
  local f = io.open(tmpPath, 'wb')
  if not f then return false end
  local ok = f:write(data)
  local closed = f:close()
  if ok and closed then
    local moved = FS:renameFile(tmpPath, path)
    if moved == 0 or moved == true then return true end
  end
  if FS:fileExists(tmpPath) then FS:removeFile(tmpPath) end
  return false
end

return M
