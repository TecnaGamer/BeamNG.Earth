-- The terrain photo carries four RGB strips. Use the installed block's own colours and
-- slopes, including on a deferred refresh, with the old palette as a safe fallback.
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local C = dofile(dir .. '/rimtest_common.lua')
local S = dofile(dir .. '/stubs.lua')
local J = dofile(dir .. '/minijson.lua')
local ffi = require('ffi')
C.installFS()
local R = require('beamngEarth/rimskirt')
local stem = '/temp/beamngEarth/s1/hm_1_-128_0_'
local ter, base, quick, png = stem .. '7.ter', stem .. 'base.jpg', stem .. 'base_q.jpg', stem .. 'base_r10.png'
local jpeg = '\255\216\255\239\48\10'
local jfif = '\255\216\255\224\0\16JFIF' .. string.rep('\0', 10) .. jpeg:sub(3)
local ihdr = '\137PNG\r\n\26\n\0\0\0\13IHDR' .. string.rep('\0', 17) .. '\0\0\48\8bnER'
local function photo(path, header, red)
  local f = assert(C.vopen(path, 'wb'))
  f:write(header, 'BNERIM01')
  for side = 1, 4 do
    for i = 0, 1023 do f:write(string.char(red, side, i % 256)) end
  end
  f:close()
end
photo(base, jfif, 71)
photo(quick, jpeg, 53)
photo(png, ihdr, 71)
local lines = R.readPhoto(base, ter, 's1', C.vopen)
local wet = R.readPhoto(png, stem .. '8_wet.ter', 's1', C.vopen)
for k, side in ipairs(R.SIDES) do
  T.check(lines[side] == wet[side] and lines[side]:byte(2) == k, 'photo order ' .. side)
end
local count = C.opened
for _, path in ipairs({ base:gsub('s1', 's2'), stem .. 'base../bad.jpg', stem .. 'base_ext.jpg',
                        '/temp/beamngEarth/s1/hm_1_-128_01_base.jpg' }) do
  T.check(not R.readPhoto(path, ter, 's1', C.vopen), 'reject ' .. path)
end
T.check(not R.readPhoto(base, ter, 's2', C.vopen) and C.opened == count, 'reject before opening')
local broken = stem .. 'base_g2.jpg'
for _, bytes in ipairs({ jpeg .. 'BNERIM01abc', jpeg .. 'BNERIM02', '\255\216\255\219' }) do
  local f = assert(C.vopen(broken, 'wb')); f:write(bytes); f:close()
  T.check(not R.readPhoto(broken, ter, 's1', C.vopen), 'missing, unsupported or truncated marker')
end

local N = 512
C.writeTer(ter, N, function(i, j) return 2000 + 2 * i + 3 * j end)
local east = { hq = {}, mat = {} }
for k, side in ipairs(R.SIDES) do
  local hq, mat = R.readTerLines(ter, N, side, C.vopen, 0, N, { inner = {} }, {}, nil, side == 'W' and east or nil)
  if side == 'E' then
    local same = true
    for j = 0, N - 1 do same = same and hq.inner[j] == east.hq.inner[j] and hq[j] == east.hq[j] end
    T.check(same, 'paired and independent heights agree')
  end
  local p = { side = side, N = N, sq = 1, maxH = 65536, edge = lines[side] }
  local nv = R.quadCount(N) * 4
  local pos, nrm = ffi.new('float[?]', 3 * nv), ffi.new('float[?]', 3 * nv)
  p.col = ffi.new('uint32_t[?]', nv)
  R.planSide(p, hq, mat, pos, nrm)
  for face = 0, 1 do
    local start = 4 * R.quadIndex(2, face, N)
    for i = start, start + 3 do
      local along = pos[3 * i + (k <= 2 and 0 or 1)]
      T.check(p.col[i] == 4278190080 + 71 + 256 * k + 65536 * 2 * along, 'colour at vertex ' .. side)
      local len = math.sqrt(14)
      T.check(math.abs(nrm[3 * i] + 2 / len) < 1e-6 and math.abs(nrm[3 * i + 1] + 3 / len) < 1e-6
        and math.abs(nrm[3 * i + 2] - 1 / len) < 1e-6, 'terrain normal on top and curtain ' .. side)
    end
  end
  local key = R.sideKey(N, 1, 65536, hq, mat, nil, p.edge)
  hq.inner[2] = hq.inner[2] + 1
  T.check(key ~= R.sideKey(N, 1, 65536, hq, mat, nil, p.edge), 'slope participates in reuse')
end

local function visible()
  local n = 0
  for _, o in ipairs(S.liveOf('TSStatic')) do if not o.hidden then n = n + 1 end end
  return n
end
local reads = 0
R.init({ isRenderEnabled = function() return true end, inViewFrame = function() return false end,
  open = function(path, mode)
    if path:find('_base') then reads = reads + 1 end
    return C.vopen(path, mode)
  end, templateDir = C.TPL_DIR, readFile = C.readReal, decodeJson = J.decode })
local free = { try = function() return true end, charge = function() end }
local gen = R.onInstall({ terPath = ter, N = N, sq = 1, x0 = -512, y0 = -512, zBase = -20, maxH = 500,
                          session = 's1', aid = 1 })
R.onPhoto(quick)
C.sides(R, free, 4)
T.check(R.state().gen == gen and reads == 1 and visible() == 4, 'one read, no restart before the first read')
local writes = R.state().writes
R.onPhoto(base)
C.sides(R, free, 2)
T.check(visible() == 4, 'previous generation covers a photo-only refresh')
R.setShown(false)
T.check(visible() == 0, 'hide while refreshing')
R.setShown(true)
C.sides(R, free, 2)
T.check(R.state().writes == writes + 4 and reads == 2 and visible() == 4, 'replace all four changed sides together')
R.onPhoto(base)
T.check(R.state().gen == gen + 1, 'same path does nothing')
R.onPhoto(png)
C.sides(R, free, 4)
T.check(R.state().writes == writes + 4 and reads == 3 and visible() == 4, 'unchanged colours reuse all four sides')
R.onPhoto(quick)
C.sides(R, free, 1)
R.onPhoto(png)
R.onPhoto(base)
T.check(visible() == 4, 'a second revision during a refresh keeps the old rim visible')
C.sides(R, free, 4)
C.sides(R, free, 4)
T.check(reads == 5 and visible() == 4 and R.state().cur.done, 'coalesce overlapping refreshes')
R.clear(true)
T.check(S.calls.reloadCollision == nil, 'no collision reload')
C.cleanup()
T.done('test_rimskirt_photo')
