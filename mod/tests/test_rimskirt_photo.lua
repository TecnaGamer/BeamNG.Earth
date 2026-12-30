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

-- The generated DDS is one sRGB level the engine can read. Its reader refuses uncompressed DX10 formats and the rim
-- then shows the missing-texture yellow (game log, 2026-12-29), so only the formats of the game's own DX10 files pass:
-- BC1 / BC4 / BC5 / BC6H / BC7; a colour map needs a _SRGB one.
local ENGINE_SRGB = { [72] = 'BC1', [99] = 'BC7' }
local function u32(s, at)
  local a, b, c, d = s:byte(at + 1, at + 4)
  return a + 256 * (b + 256 * (c + 256 * d))
end
-- (r, g, b, a) of texel x, y: a solid BC7 mode 6 block only (all indices 0: endpoint 0), nil for anything else
local function texel(s, x, y)
  local w = u32(s, 16)
  local at = 148 + 16 * (math.floor(y / 4) * (w / 4) + math.floor(x / 4))
  local bits, n = {}, 0
  for k = 1, 16 do
    local v = s:byte(at + k)
    if not v then return nil end
    for _ = 1, 8 do bits[n], n, v = v % 2, n + 1, math.floor(v / 2) end
  end
  for i = 0, 5 do if bits[i] ~= 0 then return nil end end
  if bits[6] ~= 1 then return nil end
  for i = 65, 127 do if bits[i] ~= 0 then return nil end end
  local out = {}
  for c = 0, 3 do
    local v = bits[63]
    for i = 0, 6 do v = v + bits[7 + 14 * c + i] * 2 ^ (i + 1) end
    out[c + 1] = v
  end
  return out[1], out[2], out[3], out[4]
end
local dds = R.edgeDDS(lines)
local texW, texH = u32(dds, 16), u32(dds, 12)
T.check(dds:sub(1, 4) == 'DDS ' and u32(dds, 4) == 124 and dds:sub(85, 88) == 'DX10' and u32(dds, 132) == 3
  and u32(dds, 140) == 1, 'DDS header')
T.check(ENGINE_SRGB[u32(dds, 128)] ~= nil, 'a DX10 sRGB format the engine reads, not ' .. u32(dds, 128))
T.check(texW == 4096 and texH == 16 and u32(dds, 28) == 1 and #dds == 148 + texW * texH and u32(dds, 20) == texW * texH,
  'one level of 16 byte blocks')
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
      if u < 0.5 / 1024 or u > 1023.5 / 1024 or v ~= (row - 0.5) / 4 then ok = false end
    end
    T.check(ok and #blob == t.nv * 8, 'UVs cannot wrap or cross rows ' .. n .. side)
    -- what the mapping samples: the texel at a slot's u and this side's v is the photo's sample there
    for _, i in ipairs({ 0, 19, 254, 255, 1023 }) do
      local r, g, b, a = texel(dds, math.floor((i + 0.5) / 1024 * texW), math.floor((row - 0.5) / 4 * texH))
      T.check(r and math.abs(r - 71) <= 1 and math.abs(g - row) <= 1 and math.abs(b - i % 256) <= 1 and a == 255,
        'DDS colour ' .. side .. i)
    end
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
local mat = scenetree.findObject(R.MATERIAL)
local function texture() return mat.fields.baseColorMap end
local first = texture()
T.check(ENGINE_SRGB[u32(C.readReal(C.realOf(first)), 128)] ~= nil, 'the material is given a texture the engine reads')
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
R.clear(true)
T.check(C.dirBytes(R.POOL_DIR) == 0, 'texture and shapes removed on shutdown')
T.check(S.calls.reloadCollision == nil, 'no collision reload')
C.cleanup()
T.done('test_rimskirt_photo')
