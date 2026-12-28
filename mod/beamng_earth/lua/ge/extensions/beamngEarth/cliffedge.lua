-- A projected rock wall must not end in a straight cut at the last streamed
-- geotile. Fade only towards absent neighbours, including a missing diagonal
-- at an inside corner. Nothing runs on a steady frame. See sheerrock.py.
local ffi = require('ffi')
local bit = require('bit')
local geo = require('beamngEarth/geotile')
local M = {}
local DIR = '/temp/beamngEarth/cliffedge/'
local MAX_FILES, MAX_BYTES = 64, 128 * 1024
local live, held = {}, {}
-- W E S N SW SE NW NE. Mercator tile y increases towards the south.
local dirs = {{-1,0},{1,0},{0,1},{0,-1},{-1,1},{1,1},{-1,-1},{1,-1}}

function M.neighbours(key)
  local z, x, y = geo.parse(key)
  if z ~= geo.Z then return end
  local out = {}
  for i, d in ipairs(dirs) do
    out[i] = 'g:' .. geo.key((x + d[1]) % (2 ^ z), y + d[2], z)
  end
  return out
end

local function wall(tiles, key)
  local t = tiles[key]
  return t and t.parts and t.parts.cliff and t
end

-- Does this neighbour carry a wall all the way to the indicated side?
local function reaches(t, side)
  local e = t and t.cliffEdge
  return e and e.spec and bit.band(e.spec[5], side) ~= 0
end

local corners = {{1,3}, {2,3}, {1,4}, {2,4}}
function M.mask(links, spec, tiles)
  local m = 0
  for i = 1, 4 do
    local side = bit.lshift(1, i-1)
    if bit.band(spec[5], side) ~= 0 and not wall(tiles, links[i]) then m = m + side end
  end
  -- Match the adjacent wall's taper along our shared edge at an inside
  -- corner. A missing side already covers both its corners.
  for i, pair in ipairs(corners) do
    local a, b = pair[1], pair[2]
    local x, y, corner = bit.lshift(1, a-1), bit.lshift(1, b-1), bit.lshift(1, i+3)
    if bit.band(spec[5], corner) ~= 0 and bit.band(m, x+y) == 0 and not wall(tiles, links[i+4])
        and (reaches(tiles[links[a]], y) or reaches(tiles[links[b]], x)) then
      m = m + corner
    end
  end
  return m
end

-- Enqueue at most one refresh per installed neighbour. A pending first
-- import reads the latest mask itself. Drop/reload bursts coalesce.
function M.changed(links, tiles, queue)
  for _, k in ipairs(links) do
    local t = tiles[k]
    local e = t and t.cliffEdge
    if e and e.spec and t.cliff and not e.queued and not t.exactShape.cliff
        and e.mask ~= M.mask(e.links, e.spec, tiles) then
      e.queued = true
      queue[#queue+1] = {key=k, tile=t, geo=true, what='cliff', renderOnly=true, edgeRefresh=true}
    end
  end
end

-- Plain, single-mesh CDAE. Copy only its second UV vector. The ramp's V
-- coordinate encodes the original grid address, before normal offsets.
function M.patch(bytes, spec, mask)
  if mask == 0 then return bytes end
  local at, count, cells, band = spec[1], spec[2], spec[3], spec[4]
  if #bytes > MAX_BYTES or bytes:sub(1,4) ~= '\31\0\124\0'
      or at < 8 or at % 1 ~= 0 or count < 1 or count > 2500 or count % 1 ~= 0
      or at + 8 * count > #bytes or (cells ~= 24 and cells ~= 27) or band < 1 or band > cells then return end
  local uv = ffi.new('float[?]', 2 * count)
  ffi.copy(uv, bytes:sub(at + 1, at + count * 8), count * 8)
  for p = 0, 2 * count - 2, 2 do
    local a, k = uv[p], (uv[p+1] - .5) * 1048576
    if not (a >= 0 and a <= .5 and k >= 0 and k < (cells+1)^2 and k % 1 == 0) then return end
    local x, y = k % (cells+1), math.floor(k / (cells+1))
    local d = band
    if bit.band(mask, 1) ~= 0 then d = math.min(d, x) end
    if bit.band(mask, 2) ~= 0 then d = math.min(d, cells-x) end
    if bit.band(mask, 4) ~= 0 then d = math.min(d, y) end
    if bit.band(mask, 8) ~= 0 then d = math.min(d, cells-y) end
    if bit.band(mask, 16) ~= 0 then d = math.min(d, math.max(x, y)) end
    if bit.band(mask, 32) ~= 0 then d = math.min(d, math.max(cells-x, y)) end
    if bit.band(mask, 64) ~= 0 then d = math.min(d, math.max(x, cells-y)) end
    if bit.band(mask, 128) ~= 0 then d = math.min(d, math.max(cells-x, cells-y)) end
    if d < band then
      local f = d / band
      uv[p] = a * f * f * (3 - 2 * f)
    end
  end
  return bytes:sub(1, at) .. ffi.string(uv, count * 8) .. bytes:sub(at + count * 8 + 1)
end

-- Bounded private names. Never modify a server slot or overwrite a live
-- TSStatic's file. A failed read, patch or write leaves the original usable.
local function copy(path, spec, mask)
  local slot
  for i = 1, MAX_FILES do if not live[i] then slot = i; break end end
  if not slot then return end
  local src = io.open(path, 'rb')
  if not src then return end
  local bytes = src:read(MAX_BYTES + 1)
  src:close()
  local fixed = bytes and M.patch(bytes, spec, mask)
  if not fixed then return end
  FS:directoryCreate(DIR, true)
  local target = DIR .. slot .. '.cdae'
  local out = io.open(target, 'wb')
  if not out then return end
  local ok, written = pcall(out.write, out, fixed)
  if not out:close() or not ok or not written then return end
  return target, slot
end

function M.prepare(t, tiles, walk)
  local e = t.cliffEdge
  local mask = M.mask(e.links, e.spec, tiles)
  if mask == 0 or walk.shape ~= t.parts.cliff.shape then return 0 end
  local ok, path, slot = pcall(copy, walk.shape, e.spec, mask)
  if not ok or not path then return 0 end
  walk.shape = path
  return mask, slot
end

function M.installed(t, id, mask, slot)
  t.cliffEdge.mask = mask
  if slot then live[slot], held[id] = true, slot end
end

function M.deleted(id)
  local slot = held[id]
  if slot then live[slot], held[id] = nil, nil end
end

function M.reset()
  live, held = {}, {}
end

return M
