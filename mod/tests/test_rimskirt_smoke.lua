-- nice -n 19 luajit mod/tests/test_rimskirt_smoke.lua
-- Smoke test of rimskirt.lua's pure parts (index math, plan, template validation / patch, .ter lines) and its state
-- machine against the stubbed engine. RIM_PATCHED_OUT=<file>: also write one patched side there, for
-- `python3 tools/make_rim_template.py --verify <file> 512`.
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local S = dofile(dir .. '/stubs.lua')
local J = dofile(dir .. '/minijson.lua')
local ffi = require('ffi')
local R = require('beamngEarth/rimskirt')

local N = 512
local SQ = 2
local TPL_DIR = dir .. '/../beamng_earth/levels/beamng_earth/art/shapes/beamngEarth/rim/'

local function readReal(p)
  local f = io.open(p, 'rb')
  if not f then return nil end
  local d = f:read('*all')
  f:close()
  return d
end

-- virtual paths (/temp/...) -> scratch files
local scratch = os.tmpname()
os.remove(scratch)
local real, opened = {}, 0
local function realOf(p) real[p] = real[p] or (scratch .. '_' .. p:gsub('[^%w%.]', '_')); return real[p] end
local function vopen(p, mode)
  opened = opened + 1
  if p:sub(1, 1) ~= '/' or not p:find('^/temp/') then return io.open(p, mode) end
  return io.open(realOf(p), mode)
end
FS = {
  fileExists = function(_, p) local f = io.open(realOf(p), 'rb'); if f then f:close() end; return f ~= nil end,
  removeFile = function(_, p) os.remove(realOf(p)) end,
  renameFile = function(_, a, b) return os.rename(realOf(a), realOf(b)) and 0 or -1 end,
  directoryCreate = function() end,
}

------------------------------------------------------------------------------------------
-- index math
T.check(R.clampH(0, N) == 1 and R.clampH(N, N) == N - 1 and R.clampH(7, N) == 7, 'clampH')
T.check(R.clampM(0, N) == 1 and R.clampM(N - 1, N) == N - 2 and R.clampM(7, N) == 7, 'clampM')
local ax, h, m = R.lines('N', N)
T.check(ax == 'row' and h == N - 1 and m == N - 2, 'lines N')
ax, h, m = R.lines('E', N)
T.check(ax == 'col' and h == N - 1 and m == N - 2, 'lines E')
local a, b, mm, isReal = R.slotSource('S', N - 1, N)
T.check(a == N - 1 and b == N - 1 and mm == N - 2 and isReal, 'S last slot clamps')
a, b, mm, isReal = R.slotSource('W', 0, N)
T.check(not isReal and a >= 1 and b <= N - 1, 'W padding slot 0')
T.check(not select(4, R.slotSource('E', N - 1, N)), 'E padding slot N-1')
T.check(select(4, R.slotSource('W', N - 2, N)), 'W slot N-2 real')
T.check(R.quadIndex(0, 2, N) == 2 and R.quadIndex(1, 0, N) == 3 and R.quadIndex(N - 1, 2, N) == R.quadCount(N) - 1,
  'quad order')
T.check(not pcall(R.quadIndex, 5, 2, N), 'no return quad mid-side')

------------------------------------------------------------------------------------------
-- a synthetic .ter (v9): heights q(i, j) = 1000 + 7 i + 13 j, materials 3, the forced ring 255, one hole away from
-- the corners at square (100, 1) (the S material line)
local function q(i, j) return 1000 + 7 * i + 13 * j end
local terV = '/temp/beamngEarth/s1/hm_1_0_0_1.ter'
do
  local parts = { string.char(9, N % 256, math.floor(N / 256) % 256, 0, 0) }
  for j = 0, N - 1 do
    local row = {}
    for i = 0, N - 1 do local v = q(i, j); row[#row + 1] = string.char(v % 256, math.floor(v / 256)) end
    parts[#parts + 1] = table.concat(row)
  end
  for j = 0, N - 1 do
    local row = {}
    for i = 0, N - 1 do
      local v = (j == 0 or j == N - 1 or i == 0 or i == N - 1) and 255 or 3
      if i == 100 and j == 1 then v = 255 end
      row[#row + 1] = string.char(v)
    end
    parts[#parts + 1] = table.concat(row)
  end
  parts[#parts + 1] = string.char(0, 0, 0, 0)
  local f = assert(io.open(realOf(terV), 'wb'))
  f:write(table.concat(parts))
  f:close()
end

local hqS, matS = R.readTerLines(terV, N, 'S', vopen)
T.check(hqS[0] == q(0, 1) and hqS[N - 1] == q(N - 1, 1) and matS[100] == 255 and matS[5] == 3, 'ter S row')
local hqE, matE = R.readTerLines(terV, N, 'E', vopen)
T.check(hqE[0] == q(N - 1, 0) and hqE[300] == q(N - 1, 300) and matE[300] == 3 and matE[0] == 255, 'ter E column')
T.check(not pcall(R.readTerLines, '/temp/beamngEarth/../x/y.ter', N, 'S', vopen), 'ter path with ..')
T.check(not pcall(R.readTerLines, '/levels/x/y.ter', N, 'S', vopen), 'ter path outside temp')
T.check(not pcall(R.readTerLines, terV, 1024, 'S', vopen), 'ter size mismatch')

------------------------------------------------------------------------------------------
-- plan: solid sides, the hole, orientation
local nq = R.quadCount(N)
local nv = 4 * nq
local pos, nrm = ffi.new('float[?]', 3 * nv), ffi.new('float[?]', 3 * nv)
local MAXH = 2048
local planned = {}
local totalReal = 0
local function corner(qi, c) local k = 4 * qi + c; return pos[3 * k], pos[3 * k + 1], pos[3 * k + 2] end
local function normal(qi) local k = 4 * qi; return nrm[3 * k], nrm[3 * k + 1], nrm[3 * k + 2] end
local function collapsedQuad(qi)
  local x, y, z = corner(qi, 0)
  for c = 1, 3 do
    local x2, y2, z2 = corner(qi, c)
    if x2 ~= x or y2 ~= y or z2 ~= z then return false end
  end
  return true
end
for _, side in ipairs(R.SIDES) do
  local hq, mat = R.readTerLines(terV, N, side, vopen)
  local realN, col = R.planSide({ side = side, N = N, sq = SQ, maxH = MAXH }, hq, mat, pos, nrm, nil)
  planned[side] = { realN, col }
  totalReal = totalReal + realN
  -- orientation (no reflection): every drawn horizontal quad faces up, curtains face outward
  local up, out = true, true
  local want = ({ S = { 0, -1 }, N = { 0, 1 }, W = { -1, 0 }, E = { 1, 0 } })[side]
  for s = 0, N - 1 do
    local qh, qc = R.quadIndex(s, 0, N), R.quadIndex(s, 1, N)
    if not collapsedQuad(qh) then
      local _, _, nz = normal(qh)
      if nz <= 0.5 then up = false end
      local nx, ny = normal(qc)
      if math.abs(nx - want[1]) > 1e-6 or math.abs(ny - want[2]) > 1e-6 then out = false end
    end
  end
  T.check(up, side .. ': horizontal quads face up')
  T.check(out, side .. ': curtains face outward')
  if side == 'S' then
    T.check(realN == N - 1 and col == 1, 'S: one hole collapsed')
    T.check(collapsedQuad(R.quadIndex(100, 0, N)) and collapsedQuad(R.quadIndex(100, 1, N)), 'S hole slot collapsed')
    T.check(not collapsedQuad(R.quadIndex(99, 0, N)) and not collapsedQuad(R.quadIndex(101, 0, N)), 'neighbours intact')
    local x0c = corner(R.quadIndex(0, 0, N), 0)
    T.near(x0c, R.INSET, 1e-6, 'S slot 0 outer x at the inset')
    local _, y0c = corner(R.quadIndex(5, 0, N), 0)
    T.near(y0c, R.INSET, 1e-6, 'S outer y at the inset')
    local _, _, zc = corner(R.quadIndex(5, 1, N), 0)
    T.near(zc, -R.DROP, 1e-6, 'curtain bottom zBase - DROP')
    local _, _, zh = corner(R.quadIndex(5, 0, N), 0)
    T.near(zh, q(5, 1) * MAXH / 65536, 1e-3, 'S slot 5 height h(5, 1)')
    local rx = normal(R.quadIndex(0, 2, N))
    T.check(rx < -0.99, 'S slot 0 return faces W')
    rx = normal(R.quadIndex(N - 1, 2, N))
    T.check(rx > 0.99, 'S slot N-1 return faces E')
  elseif side == 'W' or side == 'E' then
    T.check(realN == N - 2 and col == 2, side .. ': padding slots 0 and N-1 collapsed')
    T.check(collapsedQuad(R.quadIndex(0, 2, N)) and collapsedQuad(R.quadIndex(N - 1, 2, N)), side .. ': returns collapsed')
  else
    T.check(realN == N and col == 0, 'N: solid')
  end
end
-- (solid fixture: 4N - 4 real squares; here one is a hole)
T.check(totalReal == 4 * N - 4 - 1, 'real slots 4N - 4 minus the hole')

------------------------------------------------------------------------------------------
-- template: the committed rim_512 validates; corrupt copies do not; the patch writes what it says
local tplBytes = readReal(TPL_DIR .. 'rim_512.cdae')
local sc = J.decode(readReal(TPL_DIR .. 'rim_512.json'))
local ok, t = pcall(R.validateTemplate, tplBytes, sc, N)
T.check(ok, 'rim_512 validates: ' .. tostring(not ok and t or ''))
T.check(not pcall(R.validateTemplate, tplBytes, sc, 1024), 'wrong N rejected')
local at = sc.offsets.shapeRadius
local bad = tplBytes:sub(1, at) .. string.char(0xcb) .. tplBytes:sub(at + 2)
T.check(not pcall(R.validateTemplate, bad, sc, N), 'bad scalar tag rejected')
T.check(not pcall(R.validateTemplate, tplBytes .. 'x', sc, N), 'wrong length rejected')
local sc2 = J.decode(readReal(TPL_DIR .. 'rim_512.json'))
sc2.vmap[1], sc2.vmap[2] = sc2.vmap[2], sc2.vmap[2]
T.check(not pcall(R.validateTemplate, tplBytes, sc2, N), 'vmap not a permutation rejected')

local function beFloat(s, at0) -- the float32 after the 0xca tag at 0-based at0
  local f = ffi.new('float[?]', 1)
  ffi.copy(f, s:sub(at0 + 2, at0 + 5):reverse(), 4)
  return f[0]
end
if ok then
  -- the S side again (the last planned was E): patch it and read the fields back
  local hq, mat = R.readTerLines(terV, N, 'S', vopen)
  local col = ffi.new('uint32_t[?]', nv)
  local cs = R.sideColour('S', N, mat, R.palette({}))
  R.planSide({ side = 'S', N = N, sq = SQ, maxH = MAXH, col = col, cs = cs }, hq, mat, pos, nrm, t.vmap)
  local out = R.patchTemplate(t, pos, nrm, col)
  T.check(#out == #tplBytes, 'patched length')
  T.check(out:sub(sc.offsets.colors + 1, sc.offsets.colors + 4 * nv) == ffi.string(col, 4 * nv), 'colors blob')
  T.check(out:sub(sc.offsets.verts + 1, sc.offsets.verts + 12 * nv) == ffi.string(pos, 12 * nv), 'verts blob')
  T.check(out:sub(sc.offsets.norms + 1, sc.offsets.norms + 12 * nv) == ffi.string(nrm, 12 * nv), 'norms blob')
  local lo, hi = R.bounds(pos, nv)
  T.check(beFloat(out, sc.offsets.shapeBounds[1]) == lo[1] and beFloat(out, sc.offsets.meshBounds[6]) == hi[3],
    'bounds written')
  T.near(beFloat(out, sc.offsets.shapeBounds[4]), N * SQ - R.INSET, 1e-3, 'S max x at the far inset')
  T.check(out:byte(sc.offsets.meshRadius + 1) == 0xca and beFloat(out, sc.offsets.meshRadius) > 0, 'mesh radius')
  -- outside the patched fields, nothing moved
  local same = out:sub(1, sc.offsets.shapeRadius + 1) == tplBytes:sub(1, sc.offsets.shapeRadius + 1)
    and out:sub(-100) == tplBytes:sub(-100)
  T.check(same, 'bytes outside the fields unchanged')
  local dest = os.getenv('RIM_PATCHED_OUT')
  if dest then
    local f = assert(io.open(dest, 'wb'))
    f:write(out)
    f:close()
    print('wrote ' .. dest)
  end
end

------------------------------------------------------------------------------------------
-- state machine against the stubbed engine
T.check(R._rimPending == false and R.step(nil) == false and opened > 0, 'idle: no work')
local openedBefore = opened
local pend = {}
local renderOn, viewFrame = true, false
R.init({
  isRenderEnabled = function() return renderOn end,
  inViewFrame = function() return viewFrame end,
  onPending = function(v) pend[#pend + 1] = v end,
  open = vopen, templateDir = TPL_DIR,
  readFile = readReal, decodeJson = J.decode,
})
T.check(R.step(nil) == false and opened == openedBefore, 'no install: step touches no file')
local info = { terPath = terV, N = N, sq = SQ, x0 = -512, y0 = -512, zBase = -20, maxH = MAXH, session = 's1', aid = 7 }
T.check(R.onInstall({ terPath = '/temp/x.ter', N = N, sq = SQ, x0 = 0, y0 = 0, zBase = 0, maxH = 1 }) == nil,
  'bad info rejected')
local g1 = R.onInstall(info)
T.check(g1 and R._rimPending and pend[#pend] == true, 'install: pending')
-- a governor that refuses: nothing runs
local refused = { try = function() return false end, charge = function() error('charged a refused unit') end }
T.check(R.step(refused) == false and R.state().cur.queued == 4, 'refused unit: nothing built')
local charged = {}
local gov = { try = function() return true end, charge = function(_, k, ms) charged[#charged + 1] = { k, ms } end }
local function drain(g) local k = 0; while R._rimPending and k < 1000 do R.step(g); k = k + 1 end; return k end
drain(gov)
local st = R.state()
T.check(st.cur.queued == 0 and not R._rimPending and pend[#pend] == false, 'four sides, then idle')
local want = R.templateUnits(N)
for _, side in ipairs(R.SIDES) do want = want + R.sideUnits(N, side) end
local allRim = true
for _, c in ipairs(charged) do if c[1] ~= 'rim' then allRim = false end end
T.check(#charged == want and allRim, 'each unit charged once as rim (' .. #charged .. ' of ' .. want .. ')')
local statics = S.liveOf('TSStatic')
T.check(#statics == 4, 'four TSStatics')
local fieldsOk = true
for _, o in ipairs(statics) do
  local f = o.fieldsAtRegister
  if f.collisionType ~= 'None' or f.dynamic ~= 'true' or f.decalType ~= 'None' or o.hidden ~= false then
    fieldsOk = false
  end
end
T.check(fieldsOk, 'collisionType None, dynamic, shown (render on)')
T.check(st.cur.aid == 7 and st.cur.session == 's1', 'ownership recorded')
local firstPaths = {}
for _, o in ipairs(statics) do firstPaths[o.fields.shapeName] = true end
-- a second install (other content: an equal side would reuse the retired object, test_rimskirt_cap.lua): the old rim
-- hidden and retired, the new one in the other pool path
renderOn = false
local info2 = {}
for k, v in pairs(info) do info2[k] = v end
info2.maxH = MAXH * 2
local g2 = R.onInstall(info2)
T.check(g2 == g1 + 1 and R.state().retired == 4 and not R.state().shown, 'reinstall: old retired, not shown')
for _, o in ipairs(S.liveOf('TSStatic')) do T.check(o.hidden, 'retired hidden') end
drain(gov)
local reused = false
for _, o in ipairs(S.liveOf('TSStatic')) do
  if R.state().cur and o.name:find('^bngEarthRim_' .. g2) and firstPaths[o.fields.shapeName] then reused = true end
end
T.check(not reused, 'new generation writes the free pool paths')
T.check(R.state().retired == 4 and not R._rimPending, 'retired kept while not shown')
R.setShown(true)
T.check(R._rimPending, 'shown: retired deletes pending')
R.step(gov)
T.check(R.state().retired == 0 and #S.liveOf('TSStatic') == 4 and not R._rimPending, 'retired deleted once shown')
-- anchors: own generation keeps, nil / other clears
R.onAnchor(g2, 9)
T.check(R.state().cur.aid == 9 and #S.liveOf('TSStatic') == 4, 'onAnchor(own gen) keeps the rim')
R.onAnchor(nil)
T.check(R.state().cur == nil and #S.liveOf('TSStatic') == 0, 'onAnchor(nil) clears')
local g3 = R.onInstall(info)
R.step(gov)
R.onAnchor(g3 - 1)
T.check(R.state().cur == nil and #S.liveOf('TSStatic') == 0, 'onAnchor(stale gen) clears')
R.onInstall(info)
R.step(gov)
R.onLoadFail()
T.check(R.state().cur == nil and #S.liveOf('TSStatic') == 0 and not R._rimPending, 'load failure clears')
-- a .ter that fails validation abandons its sides, nothing registered
R.onInstall({ terPath = '/temp/beamngEarth/s1/hm_1_0_0_99.ter', N = N, sq = SQ, x0 = 0, y0 = 0, zBase = 0, maxH = 1,
  session = 's1' })
for _ = 1, 4 do R.step(gov) end
T.check(#S.liveOf('TSStatic') == 0 and not R._rimPending, 'bad .ter: no object')
R.clear(true)
T.check(#S.liveOf('Material') == 0 and #S.liveOf('TSStatic') == 0, 'clear(true): objects and material gone')
T.check(S.calls.reloadCollision == nil, 'never reloads collision')

for _, p in pairs(real) do os.remove(p); os.remove(p .. '.tmp') end
T.done('test_rimskirt_smoke')
