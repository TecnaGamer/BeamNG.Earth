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

-- The generated DDS is one 1024 x 8 sRGB level. Check the bytes and the
-- template's actual UV vector, including both winding orders and return walls.
local dds = R.edgeDDS(lines)
T.check(#dds == 32916 and dds:sub(1, 4) == 'DDS ' and dds:sub(85, 88) == 'DX10'
  and dds:byte(129) == 29 and dds:byte(13) == 8 and dds:byte(18) == 4, 'DDS header')
for _, n in ipairs({512, 1024, 2048}) do
  local stemT = C.TPL_DIR .. 'rim_' .. n
  local meta = J.decode(C.readReal(stemT .. '.json'))
  local t = R.validateTemplate(C.readReal(stemT .. '.cdae'), meta, n)
  local at
  for _, patch in ipairs(t.patches) do if patch.field == 'tverts' then at = patch.at end end
  T.check(at and at > meta.offsets.verts and at < meta.offsets.colors, 'UV stream in template ' .. n)
  for row, side in ipairs(R.SIDES) do
    local blob = R.edgeUV(t, side)
    local uv = ffi.cast('const float *', blob)
    local ok = true
    for j = 0, t.nv - 1 do
      local u, v = uv[2 * j], uv[2 * j + 1]
      if u < 0.5 / 1024 or u > 1023.5 / 1024 or (v ~= (2*row - 1.5) / 8 and v ~= (2*row - 0.5) / 8) then ok = false end
    end
    T.check(ok and #blob == t.nv * 8, 'UVs cannot wrap or cross rows ' .. n .. side)
    local pixel = 149 + (row - 1) * 8192 + 4 * 19
    T.check(dds:sub(pixel, pixel+3) == dds:sub(pixel+4096, pixel+4099), 'legacy line duplicated')
    T.check(dds:sub(pixel, pixel + 3) == string.char(71, row, 19, 255), 'DDS channel order ' .. side)
  end
end

local pairedPath = stem .. 'base_g3.jpg'
-- The inside and outside rows can differ. Read both marker encodings
-- and reject mismatched lengths before filling the DDS.
for _, header in ipairs({'\255\216\255\239\96\10', ihdr:sub(1, -9)..'\0\0\96\8bnER'}) do
  local f = assert(C.vopen(pairedPath, 'wb'))
  f:write(header, 'BNERIM02')
  for side = 1, 4 do
    f:write(string.rep(string.char(70, side, 30), 1024), string.rep(string.char(110, side, 40), 1024))
  end
  f:close()
  local paired = R.edgeDDS(assert(R.readPhoto(pairedPath, ter, 's1', C.vopen)))
  for side = 1, 4 do
    local off = 149 + (side-1)*8192
    T.check(paired:sub(off, off+3) == string.char(70, side, 30, 255)
      and paired:sub(off+4096, off+4099) == string.char(110, side, 40, 255), 'paired edge ' .. side)
  end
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
  local tex = R.edgeUV({ N = N, nv = nv }, side)
  local uv = ffi.cast('const float *', tex)
  for face = 0, 1 do
    local start = 4 * R.quadIndex(2, face, N)
    for i = start, start + 3 do
      local along = pos[3 * i + (k <= 2 and 0 or 1)]
      T.check(p.col[i] == 4278190080 + 71 + 256 * k + 65536 * 2 * along, 'colour at vertex ' .. side)
      T.check(uv[2 * i] == along / N, 'UV follows position ' .. side)
      local across = pos[3 * i + (k <= 2 and 1 or 0)]
      local inner = across == 1 or across == N - 1
      local row = 2*k - (inner and .5 or 1.5)
      T.check(uv[2*i+1] == row / 8, 'correct side of the strip ' .. side)
      local len = math.sqrt(14)
      T.check(math.abs(nrm[3 * i] + 2 / len) < 1e-6 and math.abs(nrm[3 * i + 1] + 3 / len) < 1e-6
        and math.abs(nrm[3 * i + 2] - 1 / len) < 1e-6, 'terrain normal on top and curtain ' .. side)
    end
  end
  -- Each side keeps the collidable edge fixed, and the outer lip and
  -- curtain meet exactly. N/E estimate the missing outer sample.
  local axis = (side == 'W' or side == 'E') and 0 or 1
  local low = side == 'S' or side == 'W'
  local inner = low and 1 or N - 1
  local dz = axis == 0 and 2 or 3
  local top, wall = {}, {}
  for face = 0, 1 do
    local start = 4 * R.quadIndex(2, face, N)
    for i = start, start + 3 do
      local along = pos[3 * i + 1 - axis]
      local z = pos[3 * i + 2]
      if pos[3 * i + axis] == inner then
        T.check(z == hq[along], 'fixed inner height ' .. side)
      elseif face == 0 then
        top[along] = z
        local expected = hq[along] + (low and -dz or dz)
        T.check(z >= expected and z <= expected + 1 / 16, 'sloping outer height ' .. side)
      elseif z ~= -R.DROP then wall[along] = z end
    end
  end
  T.check(top[2] == wall[2] and top[3] == wall[3], 'no crack above curtain ' .. side)
  local split = ffi.new('float[?]', 3 * nv)
  R.planSide(p, hq, mat, split, nrm, nil, 0, 3)
  R.planSide(p, hq, mat, split, nrm, nil, 3, N)
  T.check(ffi.string(pos, 12 * nv) == ffi.string(split, 12 * nv), 'same lip across plan slices ' .. side)
  p.outer, p.aligned = { [2] = hq[2] - 1, [3] = hq[3] + 1 }, true
  R.planSide(p, hq, mat, split, nrm, nil, 2, 3)
  local start = 4 * R.quadIndex(2, 0, N)
  for i = start, start + 3 do
    local y = split[3 * i + 1 - axis]
    local x = split[3 * i + axis]
    local z = split[3 * i + 2]
    T.check((x == inner and z == hq[y]) or (x == (low and 0 or N) and z == p.outer[y]),
      'measured lip ends on both grids ' .. side)
  end
  p.outer, p.aligned = nil, nil
  local previous = hq.inner[2]
  hq.inner[2] = hq[2] + 12
  R.planSide(p, hq, mat, split, nrm, nil, 2, 3)
  local first = 4 * R.quadIndex(2, 0, N)
  for v = first, first + 3 do
    if split[3 * v + axis] ~= inner and split[3 * v + 1 - axis] == 2 then
      local expected = low and hq.inner[2] or hq[2]
      T.check(split[3 * v + 2] == expected, 'trust measured cliff, reject isolated extrapolation ' .. side)
    end
  end
  hq.inner[2] = previous
  local key = R.sideKey(N, 1, 65536, hq, mat, nil, p.edge)
  local bytes = {}
  for i = 0, N - 1 do
    local h, inner = hq[i], hq.inner[i]
    bytes[i + 1] = string.char(h % 256, math.floor(h / 256), mat[i], inner % 256, math.floor(inner / 256))
  end
  T.check(key == 'f2|512|1|65536|-|' .. table.concat(bytes) .. p.edge, 'content key retains exact bytes')
  hq.inner[2] = hq.inner[2] + 1
  T.check(key ~= R.sideKey(N, 1, 65536, hq, mat, nil, p.edge), 'slope participates in reuse')
end

local function visible()
  local n = 0
  for _, o in ipairs(S.liveOf('TSStatic')) do if not o.hidden then n = n + 1 end end
  return n
end
local reads, terrainReads = 0, 0
R.init({ isRenderEnabled = function() return true end, inViewFrame = function() return false end,
  open = function(path, mode)
    if path:find('_base') then reads = reads + 1 end
    if path == ter then terrainReads = terrainReads + 1 end
    return C.vopen(path, mode)
  end, templateDir = C.TPL_DIR, readFile = C.readReal, decodeJson = J.decode })
local free = { try = function() return true end, charge = function() end }
local gen = R.onInstall({ terPath = ter, N = N, sq = 1, x0 = -512, y0 = -512, zBase = -20, maxH = 500,
                          session = 's1', aid = 1 })
R.onPhoto(quick)
C.sides(R, free, 4)
T.check(R.state().gen == gen and reads == 1 and visible() == 4, 'one read, no restart before the first read')
local mat = scenetree.findObject(R.MATERIAL)
local function texture() return mat.fields.baseColorMap end
local first = texture()
T.check(mat.fields.vertColor == '0' and C.readReal(C.realOf(first)) == R.edgeDDS(R.readPhoto(quick, ter, 's1', C.vopen)),
  'material uses the correct sRGB strip without multiplying vertex colours')
R.sweepPool()
T.check(FS:fileExists(first), 'sweep keeps the active texture')
local writes, bytes = R.state().writes, R.state().written
R.onPhoto(base)
R.step({ try = function() return false end })
T.check(visible() == 4 and reads == 1 and texture() == first, 'denied budget leaves the old texture and sides live')
R.setShown(false)
T.check(visible() == 0, 'hide while refreshing')
R.setShown(true)
R.step(free)
local second = texture()
T.check(second ~= first and not FS:fileExists(first) and C.readReal(C.realOf(second)) == dds, 'swap then retire')
T.check(R.state().writes == writes and R.state().written == bytes + #dds and reads == 2 and visible() == 4,
  'one small write, no geometry rebuild')
R.onPhoto(base)
T.check(R.state().gen == gen and not R._rimPending, 'same path does nothing')
R.onPhoto(png)
R.step(free)
T.check(texture() == second and R.state().written == bytes + #dds and reads == 3, 'identical strips skip reload')
R.onPhoto(base)
R.onPhoto(png)
R.onPhoto(quick)
R.step(free)
T.check(reads == 4 and visible() == 4 and texture() ~= second, 'one read for overlapping revisions')
-- A broken revision must switch back to the palette. An atlas write failure
-- on the next photo must keep the vertex fallback and respect the pool cap.
R.onPhoto(broken)
R.step(free)
C.sides(R, free, 2)
T.check(visible() == 4, 'previous generation remains visible during a fallback rebuild')
C.sides(R, free, 2)
T.check(texture() == '' and mat.fields.vertColor == '1' and visible() == 4, 'no stale texture on palette sides')
local replace = R._replace
R._replace = function(path, data)
  if path:match('%.dds$') then return false, 0 end
  return replace(path, data)
end
R.onPhoto(base)
C.sides(R, free, 4)
R._replace = replace
T.check(texture() == '' and visible() == 4 and R.state().cur.done, 'vertex colours when DDS write fails')
R.onPhoto(quick)
C.sides(R, free, 4)
T.check(texture() ~= '' and visible() == 4, 'texture recovers on next revision')
local moved = R.onInstall({ terPath = ter, base = quick, N = N, sq = 1, x0 = -384, y0 = -512,
                            zBase = -20, maxH = 500, session = 's1', aid = 1 })
C.sides(R, free, 2)
R.onPhoto(base)
C.sides(R, free, 2)
T.check(R.state().gen == moved and R.state().cur.done and C.readReal(C.realOf(texture())) == dds
  and visible() == 4, 'a final photo arriving partway through a build does not restart the geometry')
-- A late edge update keeps the old generation live until the single
-- publication. A repeated selection must not rewrite any shape.
local heights = '00000000' .. '0000803f' .. '00004040' .. string.rep('000000c7', N/2-2)
local profile = heights .. string.rep('28292a', 1024)
local z, rgb = R.profile(profile, N, 1, -20)
T.check(z[2] == 21 and z[3] == 22 and z[4] == 23 and not z[5], '2 m knots, interpolation, missing span')
T.check(not R.profile(profile:sub(2), N, 1, 0) and not R.profile('x' .. profile:sub(2), N, 1, 0),
  'truncated or non-hex profile ignored')
local pair = R.readPhoto(pairedPath, ter, 's1', C.vopen).E
local edge = R.matchEdge(pair, rgb)
T.check(edge == rgb .. pair:sub(3073), 'preserve inner colour')
R.onPhoto(pairedPath)
R.step(free)
local beforeProfile = terrainReads
R.onProfile({E = profile})
C.sides(R, free, 2)
T.check(visible() == 4, 'old rim stays live until publication')
C.sides(R, free, 2)
local payload = C.readReal(C.realOf(texture()))
local offset = 149 + 3 * 8192
T.check(visible() == 4 and payload:sub(offset, offset+2) == '()*', 'measured edge reaches live atlas')
T.check(beforeProfile > 0 and terrainReads == beforeProfile, 'late measurement reuses the same terrain lines')
local oldGen = R.state().gen
R.onProfile({E = profile})
T.check(oldGen == R.state().gen, 'identical measurement skipped')
R.clear(true)
T.check(C.dirBytes(R.POOL_DIR) == 0, 'texture and shapes removed on shutdown')
T.check(S.calls.reloadCollision == nil, 'no collision reload')
C.cleanup()
T.done('test_rimskirt_photo')
