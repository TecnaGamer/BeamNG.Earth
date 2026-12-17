-- Shared helpers for the test_rimskirt_*.lua tests (not a test itself): virtual /temp paths mapped to scratch files,
-- a synthetic v9 .ter writer, the template directory.
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local C = { dir = dir }
C.TPL_DIR = dir .. '/../beamng_earth/levels/beamng_earth/art/shapes/beamngEarth/rim/'

function C.readReal(p)
  local f = io.open(p, 'rb')
  if not f then return nil end
  local d = f:read('*all')
  f:close()
  return d
end

local scratch = os.tmpname()
os.remove(scratch)
local real = {}
C.opened, C.writes, C.renames = 0, 0, 0
local function realOf(p) real[p] = real[p] or (scratch .. '_' .. p:gsub('[^%w%.]', '_')); return real[p] end
C.realOf = realOf

-- open(path, mode) for the module's ctx.open: counts, maps /temp/... to scratch files
function C.vopen(p, mode)
  C.opened = C.opened + 1
  if mode and mode:find('w') then C.writes = C.writes + 1 end
  if not p:find('^/temp/') then return io.open(p, mode) end
  return io.open(realOf(p), mode)
end

-- install the FS global the module uses (counts renames, folder creations); findFiles lists the virtual paths this
-- helper mapped (C.realOf) that exist, directly in dir, matching a '<prefix>*' pattern
C.dirCreates = 0
local function exists(p) local f = io.open(realOf(p), 'rb'); if f then f:close() end; return f ~= nil end
function C.virtualFiles(dir, pattern)
  local pre = (pattern or '*'):gsub('%*$', '')
  local out = {}
  for vp in pairs(real) do
    local rest = vp:sub(#dir + 1)
    if vp:sub(1, #dir) == dir and not rest:find('/', 1, true) and rest:sub(1, #pre) == pre and exists(vp) then
      out[#out + 1] = vp
    end
  end
  table.sort(out)
  return out
end
-- bytes on disk of the files directly in virtual folder dir
function C.dirBytes(dir)
  local s = 0
  for _, vp in ipairs(C.virtualFiles(dir)) do
    local f = io.open(realOf(vp), 'rb')
    s = s + f:seek('end')
    f:close()
  end
  return s
end
function C.installFS()
  FS = {
    fileExists = function(_, p) return exists(p) end,
    removeFile = function(_, p) os.remove(realOf(p)) end,
    renameFile = function(_, a, b)
      C.renames = C.renames + 1
      if C.onRename then C.onRename(a, b) end
      return os.rename(realOf(a), realOf(b)) and 0 or -1
    end,
    directoryCreate = function() C.dirCreates = C.dirCreates + 1 end,
    findFiles = function(_, dir, pattern) return C.virtualFiles(dir, pattern) end,
  }
end

-- Write a v9 .ter of size N at virtual path vp: hfn(i, j) -> u16, mfn(i, j) -> material byte (default: ring 255,
-- inside 3). i = column, j = row.
function C.writeTer(vp, N, hfn, mfn)
  mfn = mfn or function(i, j) return (j == 0 or j == N - 1 or i == 0 or i == N - 1) and 255 or 3 end
  local parts = { string.char(9, N % 256, math.floor(N / 256) % 256, 0, 0) }
  for j = 0, N - 1 do
    local row = {}
    for i = 0, N - 1 do local v = hfn(i, j); row[#row + 1] = string.char(v % 256, math.floor(v / 256)) end
    parts[#parts + 1] = table.concat(row)
  end
  for j = 0, N - 1 do
    local row = {}
    for i = 0, N - 1 do row[#row + 1] = string.char(mfn(i, j)) end
    parts[#parts + 1] = table.concat(row)
  end
  parts[#parts + 1] = string.char(0, 0, 0, 0)
  local f = assert(io.open(realOf(vp), 'wb'))
  f:write(table.concat(parts))
  f:close()
end

function C.cleanup()
  for _, p in pairs(real) do os.remove(p); os.remove(p .. '.tmp') end
end

return C
