-- nice -n 19 luajit mod/tests/test_rimskirt_template.lua
-- Template round trip (tq566): patchTemplate output for every N (solid and holed / collapsed shapes) decodes in
-- `python3 tools/make_rim_template.py --verify` with bounds / centre / radii matching its own vertices; and the failure
-- cases (bad sidecar, truncated .cdae, wrong N, non-finite values) raise in validateTemplate / readTerLines / onInstall
-- before any write or any buffer allocation.
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local C = dofile(dir .. '/rimtest_common.lua')
local J = dofile(dir .. '/minijson.lua')
local ffi = require('ffi')
local R = require('beamngEarth/rimskirt')
C.installFS()

local TOOL = dir .. '/../../tools/make_rim_template.py'
local havePy = os.execute('python3 -c "import numpy" >/dev/null 2>&1') == 0
if not havePy then print('SKIP python verify: python3 + numpy not available') end
local MAXH = 2048
local function q(i, j) return 3000 + 5 * i + 11 * j + ((i * 31 + j * 17) % 23) end

local function sidecar(N) return J.decode(C.readReal(C.TPL_DIR .. 'rim_' .. N .. '.json')) end
local function tplBytes(N) return C.readReal(C.TPL_DIR .. 'rim_' .. N .. '.cdae') end

for _, N in ipairs({ 512, 1024, 2048 }) do
  local ok, t = pcall(R.validateTemplate, tplBytes(N), sidecar(N), N)
  T.check(ok, 'rim_' .. N .. ' validates: ' .. tostring(not ok and t or ''))
  if ok then
    local nv = t.nv
    local pos, nrm, col = ffi.new('float[?]', 3 * nv), ffi.new('float[?]', 3 * nv), ffi.new('uint32_t[?]', nv)
    local pal = R.palette({ 'bngEarthGroundGrass', 'bngEarthGroundAsphalt', 'bngEarthGroundGrass',
      'bngEarthGroundSand' })
    -- a holed fixture: two holes per line (a collapsed square mid-side, one next to a corner) -> collapsed shapes
    local function mfn(i, j)
      if j == 0 or j == N - 1 or i == 0 or i == N - 1 then return 255 end
      if (j == 1 or j == N - 2) and (i == 9 or i == N - 3) then return 255 end
      if (i == 1 or i == N - 2) and (j == 40 or j == N - 4) then return 255 end
      return 3
    end
    local vp = '/temp/beamngEarth/tpl/hm_1_0_0_' .. N .. '.ter'
    C.writeTer(vp, N, q, mfn)
    for _, side in ipairs(R.SIDES) do
      local hq, mat = R.readTerLines(vp, N, side, C.vopen)
      local p = { side = side, N = N, sq = 2, maxH = MAXH, col = col, cs = R.sideColour(side, N, mat, pal) }
      local realN, ncol = R.planSide(p, hq, mat, pos, nrm, t.vmap)
      T.check(ncol > 0 and realN > 0, N .. side .. ': has collapsed and drawn squares')
      local out = R.patchTemplate(t, pos, nrm, col)
      T.check(#out == #tplBytes(N), N .. side .. ': patched length unchanged')
      local co = sidecar(N).offsets.colors
      T.check(out:sub(co + 1, co + 4 * nv) == ffi.string(col, 4 * nv), N .. side .. ': colours blob written')
      local lo, hi = R.bounds(pos, nv)
      T.check(lo[1] <= hi[1] and lo[3] <= hi[3], N .. side .. ': bounds ordered')
      if havePy and (side == 'S' or side == 'W' or N == 512) then
        local f = C.realOf('/temp/out_' .. N .. side .. '.cdae')
        local h = assert(io.open(f, 'wb')); h:write(out); h:close()
        local rc = os.execute(string.format('nice -n 19 python3 -I %q --verify %q %d >/dev/null 2>&1', TOOL, f, N))
        T.check(rc == 0, N .. side .. ': python --verify of the patched shape')
        os.remove(f)
      end
    end
    if havePy then   -- negative control: --verify must fail on a copy whose centre was corrupted after the patch
      local hq, mat = R.readTerLines(vp, N, 'S', C.vopen)
      R.planSide({ side = 'S', N = N, sq = 2, maxH = MAXH }, hq, mat, pos, nrm, t.vmap)
      local out = R.patchTemplate(t, pos, nrm)
      local at = sidecar(N).offsets.shapeCenter[1]
      local bad = out:sub(1, at + 1) .. string.char(0x41, 0x20, 0, 0) .. out:sub(at + 6)  -- centre x = 10.0
      local f = C.realOf('/temp/bad_' .. N .. '.cdae')
      local h = assert(io.open(f, 'wb')); h:write(bad); h:close()
      local rc = os.execute(string.format('nice -n 19 python3 -I %q --verify %q %d >/dev/null 2>&1', TOOL, f, N))
      T.check(rc ~= 0, N .. ': python --verify rejects a wrong centre (negative control)')
      os.remove(f)
    end
  end
end

------------------------------------------------------------------------------------------
-- failure cases: all raise in the pure validators (nothing written, nothing allocated)
local N = 512
local good, gsc = tplBytes(N), sidecar(N)
local function bad(fn, msg) T.check(not pcall(fn), msg) end
local function mut(f) local sc = sidecar(N); f(sc); return sc end
local function v(bytes, sc, n) return function() return R.validateTemplate(bytes, sc, n or N) end end
local ffiNew, nNew = ffi.new, 0
ffi.new = function(...) nNew = nNew + 1; return ffiNew(...) end
local w0, r0 = C.writes, C.renames

bad(v(good, gsc, 1024), 'wrong N (1024 vs the 512 sidecar)')
bad(v(good, gsc, 500), 'N not a supported size')
bad(v(good, mut(function(s) s.N = 1024 end)), 'sidecar N differs')
bad(v(good, mut(function(s) s.format = 1 end)), 'sidecar format 1 (pre-colour) rejected')
bad(v(good, mut(function(s) s.material = 'x' end)), 'sidecar material')
bad(v(good, mut(function(s) s.fileLength = s.fileLength + 1 end)), 'sidecar fileLength')
bad(v(good, mut(function(s) s.versionWord = 1 end)), 'sidecar version word')
bad(v(good, mut(function(s) s.nv = s.nv + 4 end)), 'sidecar nv')
bad(v(good, mut(function(s) s.offsets = nil end)), 'sidecar without offsets')
bad(v(good, mut(function(s) s.vmap = nil end)), 'sidecar without vmap')
bad(v(good, mut(function(s) s.vmap[#s.vmap] = nil end)), 'short vmap')
bad(v(good, mut(function(s) s.vmap[3] = s.vmap[4] end)), 'duplicate vmap entry')
bad(v(good, mut(function(s) s.vmap[3] = s.nv end)), 'vmap out of range')
bad(v(good, mut(function(s) s.vmap[3] = 0 / 0 end)), 'vmap NaN')
bad(v(good, mut(function(s) s.offsets.verts = 0 / 0 end)), 'verts offset NaN')
bad(v(good, mut(function(s) s.offsets.verts = math.huge end)), 'verts offset inf')
bad(v(good, mut(function(s) s.offsets.norms = s.offsets.verts end)), 'verts / norms overlap')
bad(v(good, mut(function(s) s.material = 'bngEarthRim' end)), 'format-1 material name rejected')
bad(v(good, mut(function(s) s.offsets.colors = nil end)), 'sidecar without a colors offset (format 1 shape)')
bad(v(good, mut(function(s) s.offsets.colors = s.offsets.norms end)), 'colors offset on the norms blob')
bad(v(good, mut(function(s) s.offsets.colors, s.offsets.verts = s.offsets.verts, s.offsets.colors end)),
  'verts / colors offsets swapped')
bad(function()   -- one placeholder colour byte changed: the colours blob check catches it
  local at = gsc.offsets.colors + 4 * gsc.vmap[7] + 1
  local b = good:sub(1, at - 1) .. string.char((good:byte(at) + 1) % 256) .. good:sub(at + 1)
  return R.validateTemplate(b, gsc, N)
end, 'colors blob not the placeholder')
bad(function()
  local at = gsc.offsets.colors
  local b = good:sub(1, at - 2) .. string.char(0, 1) .. good:sub(at + 1)
  return R.validateTemplate(b, gsc, N)
end, 'colors bin header length wrong')
bad(v(good, mut(function(s) s.offsets.shapeRadius = s.offsets.shapeRadius + 1 end)), 'scalar offset off its 0xca tag')
bad(v(good, mut(function(s) s.offsets.meshBounds[2] = -1 end)), 'negative scalar offset')
bad(v(good, mut(function(s) s.offsets.shapeBounds[6] = nil end)), 'bounds with five entries')
bad(v(good, mut(function(s) s.offsets.shapeCenter[1] = 1.5 end)), 'fractional offset')
bad(v(good, mut(function(s) s.offsets.shapeBounds[1] = s.offsets.shapeBounds[2] end)), 'overlapping scalars')
bad(v(good:sub(1, #good - 1), gsc), 'truncated by one byte')
bad(v(good:sub(1, math.floor(#good / 2)), gsc), 'truncated .cdae (half)')
bad(v('', gsc), 'empty .cdae')
bad(v(nil, gsc), 'missing .cdae')
bad(v(good, nil), 'missing sidecar')
bad(v(good .. 'x', gsc), 'extra byte')
bad(v('\0\0\0\0' .. good:sub(5), gsc), 'wrong version word in the file')
bad(function()
  local b = good:sub(1, gsc.offsets.verts - 2) .. string.char(0xc5, 0, 1) .. good:sub(gsc.offsets.verts + 1)
  return R.validateTemplate(b, gsc, N)
end, 'verts bin header length wrong')
-- the CDAE vector's count / element size before each blob's bin header, and the embedded material name (not only the
-- sidecar's): one byte changed each, everything else intact
local function flip(at1, to)       -- byte at 1-based at1 set to to
  return good:sub(1, at1 - 1) .. string.char(to) .. good:sub(at1 + 1)
end
local function badWhy(fn, why, msg)   -- rejected, for this reason
  local ok, err = pcall(fn)
  T.check(not ok and tostring(err):find(why, 1, true) ~= nil, msg .. ' (' .. tostring(err) .. ')')
end
for _, f in ipairs({ 'verts', 'colors', 'norms' }) do
  local h = gsc.offsets[f] - 2                 -- (bin16 at N = 512: the header's 0xc5, 1-based)
  T.check(good:byte(h) == 0xC5, f .. ': bin16 header where expected')
  local el = f == 'colors' and 4 or 12
  T.check(good:byte(h - 1) == el and good:byte(h - 4) == 0xCD, f .. ': count (uint16) and element size precede it')
  local why = f .. ' vector count / element size'
  badWhy(v(flip(h - 1, el == 4 and 12 or 4), gsc), why, f .. ': wrong element size before the blob')
  badWhy(v(flip(h - 2, (good:byte(h - 2) + 1) % 256), gsc), why, f .. ': wrong vector count before the blob')
  badWhy(v(flip(h - 4, 0xCE), gsc), why, f .. ': count packed as another int type')
end
do
  local mat = 'bngEarthRim2'
  local at = good:find(string.char(0xAC) .. mat, 1, true)
  T.check(at ~= nil and at > #good - 64, 'material name in the tail')
  if at then
    badWhy(v(flip(at + #mat, string.byte('3')), gsc), 'embedded material', 'embedded material renamed (bngEarthRim3)')
    badWhy(v(flip(at - 1, 2), gsc), 'embedded material', 'embedded material count 2')
    -- the format-1 material name (one byte shorter) in the file: rejected even with a matching sidecar
    local f1 = good:sub(1, at - 1) .. string.char(0xAB) .. 'bngEarthRim' .. good:sub(at + 1 + #mat)
    local s1 = mut(function(s) s.fileLength = #f1 end)
    badWhy(v(f1, s1), 'embedded material', 'embedded format-1 material')
  end
end
T.check(pcall(R.validateTemplate, good, gsc, N), 'control: the untouched pair still validates')

-- readTerLines: raises before reading past the header / before any allocation
local vp = '/temp/beamngEarth/tpl/hm_1_0_0_1.ter'
C.writeTer(vp, N, q)
local function trunc(path, n)
  local data = C.readReal(C.realOf(vp))
  local f = assert(io.open(C.realOf(path), 'wb')); f:write(data:sub(1, n)); f:close()
end
trunc('/temp/beamngEarth/tpl/hm_1_0_0_2.ter', 5 + 2 * N * N + N * N)       -- missing the trailer
trunc('/temp/beamngEarth/tpl/hm_1_0_0_3.ter', 3)
trunc('/temp/beamngEarth/tpl/hm_1_0_0_4.ter', 0)
local function lines(p, n, side) return function() return R.readTerLines(p, n or N, side or 'S', C.vopen) end end
T.check(pcall(lines(vp)), 'control: the fixture reads')
bad(lines('/temp/beamngEarth/tpl/hm_1_0_0_2.ter'), 'truncated .ter')
bad(lines('/temp/beamngEarth/tpl/hm_1_0_0_3.ter'), 'header-only .ter')
bad(lines('/temp/beamngEarth/tpl/hm_1_0_0_4.ter'), 'empty .ter')
bad(lines('/temp/beamngEarth/tpl/hm_1_0_0_5.ter'), 'missing .ter')
bad(lines(vp, 1024), '.ter of another N')
bad(lines(vp, 513), 'unsupported N')
bad(lines(vp, N, 'X'), 'unknown side')
bad(lines('/temp/beamngEarth/../tpl/hm_1_0_0_1.ter'), '.. in the path')
bad(lines('/levels/x/hm_1_0_0_1.ter'), 'path outside /temp/beamngEarth')
bad(lines(nil), 'nil path')
-- wrong version byte
do
  local data = C.readReal(C.realOf(vp))
  local f = assert(io.open(C.realOf('/temp/beamngEarth/tpl/hm_1_0_0_6.ter'), 'wb')); f:write(string.char(8) .. data:sub(2)); f:close()
  bad(lines('/temp/beamngEarth/tpl/hm_1_0_0_6.ter'), '.ter version 8')
end

-- non-finite install info: onInstall rejects (nil), registers nothing, opens nothing
R.init({ open = C.vopen, templateDir = C.TPL_DIR, readFile = C.readReal, decodeJson = J.decode })
local opened0 = C.opened
local base = { terPath = vp, N = N, sq = 2, x0 = 0, y0 = 0, zBase = 0, maxH = MAXH, session = 'tpl' }
for _, k in ipairs({ 'sq', 'x0', 'y0', 'zBase', 'maxH' }) do
  for _, badv in ipairs({ 0 / 0, math.huge, -math.huge }) do
    local info = {}
    for kk, vv in pairs(base) do info[kk] = vv end
    info[k] = badv
    T.check(R.onInstall(info) == nil and not R._rimPending, 'onInstall rejects ' .. k .. ' = ' .. tostring(badv))
  end
end
do local info = {}; for kk, vv in pairs(base) do info[kk] = vv end; info.maxH = 0
  T.check(R.onInstall(info) == nil, 'onInstall rejects maxH = 0') end
T.check(C.opened == opened0 and R.state().cur == nil, 'rejected installs opened no file, kept no rim')

T.check(C.writes == w0 and C.renames == r0, 'no write / rename in any failure case above')
T.check(nNew == 0, 'no buffer allocated in any failure case above (ffi.new calls: ' .. nNew .. ')')

-- a rim whose template is bad: the pipeline stops at validation (no buffer, no write, no object, no pool file)
do
  local scratchBad = {}
  R._reset()
  R.init({ open = C.vopen, templateDir = C.TPL_DIR, readFile = function(p) return (C.readReal(p) or ''):sub(1, 1000) end,
    decodeJson = J.decode })
  local S = dofile(dir .. '/stubs.lua')
  local g = R.onInstall(base)
  local gov = { try = function() return true end, charge = function() end }
  for _ = 1, 4 do R.step(gov) end
  T.check(g and nNew == 0 and C.writes == w0 and #S.liveOf('TSStatic') == 0, 'truncated template: nothing built, nothing written')
  T.check(not R._rimPending, 'truncated template: queue drained, no pending work')
end
ffi.new = ffiNew
C.cleanup()
T.done('test_rimskirt_template')
