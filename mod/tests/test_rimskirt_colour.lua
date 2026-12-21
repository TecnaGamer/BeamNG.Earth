-- nice -n 19 luajit mod/tests/test_rimskirt_colour.lua
-- rimskirt per-vertex colour (tq566-rimcolour, format 2):
--  * GROUND_RGB equals server/l0roads.py's, the aliases resolve, the road set equals surface.py's ASPHALT_OLD names;
--  * palette: ids resolved through the .ter's own listing (unknown / past the listing: dirt), the curtain shade;
--  * the rim's desaturation (RIM_DESAT_PCT toward the integer luma, round half up; in the palette key);
--  * the side's far colour (integer mean, round half up, holes and roads excluded; none: dirt; then desaturated) and
--    the road grey (the mean's luma, not desaturated);
--  * per quad (checked against each corner's own position, not the planner's corner order): inner corners the
--    neighbour's colour, outer the far colour (the fade), curtains 85 %, roads grey on both edges, collapsed slots far,
--    every vertex written (a pre-filled buffer keeps nothing), alpha 255;
--  * deterministic bytes: two runs and any range split give the same colours blob;
--  * keys: the content key carries the format and the resolved colours; pool names rim_f2_*; a format-1 pool file or
--    the format-1 material is never loaded or bound; the end to end build writes the colours into the shape.
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local C = dofile(dir .. '/rimtest_common.lua')
local S = dofile(dir .. '/stubs.lua')
local J = dofile(dir .. '/minijson.lua')
local ffi = require('ffi')
C.installFS()
local R = require('beamngEarth/rimskirt')
local floor = math.floor

------------------------------------------------------------------------------------------
-- the tables against the server's: the evaluated server tables in fixtures/rim_colour_tables.json (written and
-- checked by tools/make_rim_template.py from the parsed Python, any formatting; the fixture against the imported
-- tables: server/tests/test_l0roads.py RimColourFixtureTest), so an entry the server adds in any spelling shows here
local fx = J.decode(C.readReal(dir .. '/fixtures/rim_colour_tables.json') or 'null')
T.check(type(fx) == 'table' and type(fx.GROUND_RGB) == 'table' and type(fx.ROAD) == 'table', 'colour fixture read')
fx = fx or {}
local py, npy = fx.GROUND_RGB or {}, 0
for _ in pairs(py) do npy = npy + 1 end
T.check(npy >= 15, 'GROUND_RGB in the fixture (' .. npy .. ' entries)')
local same, nlua = true, 0
for name, c in pairs(R.GROUND_RGB) do
  nlua = nlua + 1
  local p = py[name]
  if not (p and #p == 3 and p[1] == c[1] and p[2] == c[2] and p[3] == c[3]) then
    same = false
    print('  differs: ' .. name)
  end
end
for name in pairs(py) do
  if not R.GROUND_RGB[name] then same = false; print('  missing in rimskirt.lua: ' .. name) end
end
T.check(same and nlua == npy, 'GROUND_RGB in rimskirt.lua equals server/l0roads.py (' .. nlua .. ' / ' .. npy .. ')')
T.check(fx.DIRT == 'beamngEarthDirt' and R.DIRT == fx.DIRT, 'dirt is the server fallback too')
for alias, target in pairs(R.GROUND_ALIAS) do
  T.check(R.GROUND_RGB[target] ~= nil and R.GROUND_RGB[alias] == nil, 'alias ' .. alias .. ' -> ' .. target)
end
local roads, nr = {}, 0
for _, name in ipairs(fx.ROAD or {}) do roads[name] = true; nr = nr + 1 end
local roadSame = nr > 0
for k in pairs(roads) do if not R.ROAD[k] then roadSame = false end end
for k in pairs(R.ROAD) do if not roads[k] then roadSame = false end end
T.check(roadSame, 'ROAD equals the ASPHALT_OLD names of server/surface.py (' .. nr .. ')')

------------------------------------------------------------------------------------------
-- palette
local DIRT = R.GROUND_RGB.beamngEarthDirt
local function rgbOf(name) return R.GROUND_RGB[name] end
local NAMES = { 'bngEarthGroundGrass', 'bngEarthGroundAsphalt', 'bngEarthGroundSand', 'bngEarthGroundSomethingNew',
  'bngEarthGroundPavers', 'bngEarthGroundDusty', 'bngEarthGroundForest' }
local ID = { grass = 0, asphalt = 1, sand = 2, unknown = 3, pavers = 4, dusty = 5, forest = 6 }
local pal = R.palette(NAMES)
local function palIs(id, c) return pal.r[id] == c[1] and pal.g[id] == c[2] and pal.b[id] == c[3] end
T.check(palIs(ID.grass, rgbOf('bngEarthGroundGrass')) and palIs(ID.dusty, rgbOf('bngEarthGroundDusty')), 'ids by listing')
T.check(palIs(ID.sand, rgbOf('bngEarthGroundGolfBunker')) and palIs(ID.forest, rgbOf('bngEarthGroundBush')), 'aliases')
T.check(palIs(ID.unknown, DIRT) and palIs(7, DIRT) and palIs(200, DIRT) and palIs(255, DIRT),
  'unknown name, ids past the listing and 255: dirt')
T.check(pal.road[ID.asphalt] and pal.road[ID.pavers] and not pal.road[ID.grass] and not pal.road[7]
  and not pal.road[255], 'road flags')
T.check(#pal.key == 2 + 1024 and R.palette(NAMES).key == pal.key, 'palette key: the two constants, 4 bytes an id, stable')
local swapped = { NAMES[2], NAMES[1] }
T.check(R.palette(swapped).key ~= R.palette({ NAMES[1], NAMES[2] }).key, 'palette key follows the listing order')
T.check(R.palette({}).key == R.palette(nil).key and R.palette({ 'bngEarthGroundSomethingNew' }).key == R.palette({}).key,
  'an unknown name resolves like no name (dirt): same key')
-- curtain shade: 85 %, rounded half up, integers
local shadeOk = true
for c = 0, 255 do
  local d = R.dark(c)
  if d ~= floor(d) or math.abs(d - 0.85 * c) > 0.5 or d < 0 or d > 255 then shadeOk = false end
end
T.check(shadeOk and R.dark(100) == 85 and R.dark(255) == 217 and R.dark(10) == 9 and R.dark(0) == 0, 'dark = 85 %')
local function unpack4(v) return v % 256, floor(v / 256) % 256, floor(v / 65536) % 256, floor(v / 16777216) end
do
  local r, g, b, a = unpack4(pal.dcol[ID.grass])
  local G = rgbOf('bngEarthGroundGrass')
  local dr, dg, db = R.desat(G[1], G[2], G[3], R.RIM_DESAT_PCT)
  T.check(r == R.dark(dr) and g == R.dark(dg) and b == R.dark(db) and a == 255, 'dcol: dark per desaturated channel')
  T.check(pal.col[ID.grass] == R._pack(dr, dg, db), 'col: the desaturated colour')
end

------------------------------------------------------------------------------------------
-- the rim's desaturation: each channel RIM_DESAT_PCT % toward the integer luma, round half up, integers only
T.check(R.RIM_DESAT_PCT == 40 and pal.desat == 40, 'RIM_DESAT_PCT 40 (one constant), recorded in the palette')
T.check(R.luma(92, 106, 64) == 100 and R.luma(0, 0, 0) == 0 and R.luma(255, 255, 255) == 255, 'luma values')
do
  -- grass (92, 106, 64), Y = floor((54*92 + 183*106 + 19*64 + 128) / 256) = 100:
  -- r = floor((92*60 + 100*40 + 50) / 100) = 95, g = floor((106*60 + 4000 + 50) / 100) = 104, b = 78
  local r, g, b = R.desat(92, 106, 64, 40)
  T.check(r == 95 and g == 104 and b == 78, 'grass at 40 %: (95, 104, 78) (' .. r .. ', ' .. g .. ', ' .. b .. ')')
  -- a tie rounds up: (1, 0, 0) has Y = 0; at 50 % red is exactly 0.5 -> 1
  T.check(R.luma(1, 0, 0) == 0 and R.desat(1, 0, 0, 50) == 1, 'desat: a half rounds up')
  local ok, between, grey, ident, full = true, true, true, true, true
  for _, c in ipairs({ { 0, 0, 0 }, { 255, 255, 255 }, { 255, 0, 0 }, { 0, 255, 0 }, { 0, 0, 255 }, { 214, 200, 160 },
    { 62, 70, 42 }, { 1, 2, 3 }, { 250, 3, 128 } }) do
    local y = R.luma(c[1], c[2], c[3])
    for pct = 0, 100, 5 do
      local o = { R.desat(c[1], c[2], c[3], pct) }
      for i = 1, 3 do
        local v = o[i]
        if v ~= floor(v) or v < 0 or v > 255 then ok = false end
        -- round half up: v - 0.5 <= exact < v + 0.5, in integer hundredths
        local h = c[i] * (100 - pct) + y * pct
        if not (100 * v - 50 <= h and h < 100 * v + 50) then ok = false end
        if not (v >= math.min(c[i], y) and v <= math.max(c[i], y)) then between = false end
        if pct == 0 and v ~= c[i] then ident = false end
        if pct == 100 and v ~= y then full = false end
      end
    end
  end
  for v = 0, 255 do
    local r, g, b = R.desat(v, v, v, 40)
    if r ~= v or g ~= v or b ~= v then grey = false end
  end
  T.check(ok, 'desat: integers 0..255, rounded half up (in exact hundredths)')
  T.check(between, 'desat: each channel between itself and the luma')
  T.check(ident and full, 'desat: 0 % is the colour, 100 % its luma')
  T.check(grey, 'desat: a grey stays the same grey')
end
-- the key follows the constant (output made with another percent is never reused); col follows it, r / g / b do not
do
  local saved = R.RIM_DESAT_PCT
  R.RIM_DESAT_PCT = 0
  local p0 = R.palette(NAMES)
  R.RIM_DESAT_PCT = 41
  local p41 = R.palette(NAMES)
  R.RIM_DESAT_PCT = saved
  T.check(p0.key ~= pal.key and p41.key ~= pal.key and p0.key:sub(3) == pal.key:sub(3),
    'palette key changes with RIM_DESAT_PCT (the colour part alone would not)')
  local G = rgbOf('bngEarthGroundGrass')
  T.check(p0.col[ID.grass] == R._pack(G[1], G[2], G[3]) and pal.col[ID.grass] ~= p0.col[ID.grass]
    and p0.r[ID.grass] == pal.r[ID.grass], '0 %: GROUND_RGB as is; r / g / b stay GROUND_RGB at any percent')
  local saved2 = R.CURTAIN_PCT
  R.CURTAIN_PCT = 80
  T.check(R.palette(NAMES).key ~= pal.key, 'palette key changes with CURTAIN_PCT')
  R.CURTAIN_PCT = saved2
  local grassLine = {}
  for i = 0, 511 do grassLine[i] = ID.grass end
  local cs0 = R.sideColour('S', 512, grassLine, p0)
  T.check(cs0.F == p0.col[ID.grass], '0 %: far of an all-grass side is grass as is')
  R.RIM_DESAT_PCT = 101
  T.check(not pcall(R.palette, NAMES), 'RIM_DESAT_PCT past 100 rejected')
  R.RIM_DESAT_PCT = 12.5
  T.check(not pcall(R.palette, NAMES), 'fractional RIM_DESAT_PCT rejected')
  R.RIM_DESAT_PCT = saved
end

------------------------------------------------------------------------------------------
-- the side's far colour and road grey
local N = 512
local function filled(v) local t = {}; for i = 0, N - 1 do t[i] = v end; return t end
do
  -- W: real slots 1..N-2 read mat[s]; two non-hole slots, grass + dusty: g (106 + 141) / 2 = 123.5 -> 124 (half up)
  local mat = filled(255)
  mat[5], mat[9] = ID.grass, ID.dusty
  local cs = R.sideColour('W', N, mat, pal)
  T.check(cs.mean[1] == 124 and cs.mean[2] == 124 and cs.mean[3] == 88, 'mean: of GROUND_RGB, round half up ('
    .. table.concat(cs.mean, ',') .. ')')
  local y = floor((54 * 124 + 183 * 124 + 19 * 88 + 128) / 256)
  T.check(cs.grey == y, 'grey: integer luma of the mean (not desaturated)')
  -- far = the mean desaturated: Y = floor(31188 / 256) = 121; (124*60 + 121*40 + 50) / 100 = 123.3 -> 123,
  -- 88 -> (5280 + 4840 + 50) / 100 = 101.7 -> 101
  local fr, fg, fb = R.desat(124, 124, 88, R.RIM_DESAT_PCT)
  T.check(y == 121 and fr == 123 and fg == 123 and fb == 101 and cs.rgb[1] == fr and cs.rgb[2] == fg
    and cs.rgb[3] == fb, 'far: the mean desaturated 40 % (' .. table.concat(cs.rgb, ',') .. ')')
  T.check(cs.F == R._pack(fr, fg, fb) and cs.dF == R._pack(R.dark(fr), R.dark(fg), R.dark(fb)), 'far packed')
  local r, g, b, a = unpack4(cs.G)
  T.check(r == cs.grey and g == cs.grey and b == cs.grey and a == 255, 'road grey neutral')
  -- roads and holes do not count; padding slots (W slot 0 / N-1 read mat[1] / mat[N-2]) do not count
  mat[6], mat[7] = ID.asphalt, ID.pavers
  mat[1], mat[N - 2] = 255, 255
  T.check(R.sideColour('W', N, mat, pal).F == cs.F, 'far: roads excluded')
  mat[1] = ID.forest
  local cs2 = R.sideColour('W', N, mat, pal)
  T.check(cs2.F ~= cs.F, 'W slot 1 counts')
  local all = filled(ID.asphalt)
  local dd = R._pack(R.desat(DIRT[1], DIRT[2], DIRT[3], R.RIM_DESAT_PCT))
  T.check(R.sideColour('S', N, all, pal).F == dd, 'all road: far = dirt (desaturated)')
  T.check(R.sideColour('S', N, filled(255), pal).F == dd, 'all hole: far = dirt (desaturated)')
  -- S counts its corner slots (slot 0 reads mat[1], slot N-1 mat[N-2]): an independent sum in slot order
  local m2 = filled(ID.grass)
  for i = 100, 140 do m2[i] = ID.dusty end
  m2[1], m2[N - 2], m2[300], m2[301] = ID.sand, ID.forest, 255, ID.asphalt
  local sr, sg, sb, n = 0, 0, 0, 0
  for s = 0, N - 1 do
    local m = m2[math.max(1, math.min(N - 2, s))]
    if m ~= 255 and not pal.road[m] then sr, sg, sb, n = sr + pal.r[m], sg + pal.g[m], sb + pal.b[m], n + 1 end
  end
  local cs3 = R.sideColour('S', N, m2, pal)
  T.check(cs3.mean[1] == floor(sr / n + 0.5) and cs3.mean[2] == floor(sg / n + 0.5)
    and cs3.mean[3] == floor(sb / n + 0.5), 'S mean: independent mean')
end

------------------------------------------------------------------------------------------
-- per-quad colours, checked against each corner's own position
local SQ, MAXH = 2, 2048
local function lineMat(side)
  -- along the side: grass, a road crossing (slots 200..215 asphalt, 216..219 pavers), a hole at 300, sand at
  -- 400..410, dusty corners (the S/N return curtains), unknown at 50
  local m = filled(ID.grass)
  m[0], m[N - 1] = 255, 255
  for i = 200, 215 do m[i] = ID.asphalt end
  for i = 216, 219 do m[i] = ID.pavers end
  m[300] = 255
  for i = 400, 410 do m[i] = ID.sand end
  m[1], m[N - 2] = ID.dusty, ID.dusty
  m[50] = ID.unknown
  return m
end
local hq = {}
for i = 0, N - 1 do hq[i] = 3000 + 7 * i end
local nv = 4 * R.quadCount(N)
local BAD = 3735928559          -- 0xDEADBEEF
local function plan(side, mat, ranges, vmap)
  local pos, nrm = ffi.new('float[?]', 3 * nv), ffi.new('float[?]', 3 * nv)
  local col = ffi.new('uint32_t[?]', nv)
  for k = 0, nv - 1 do col[k] = BAD end
  local p = { side = side, N = N, sq = SQ, maxH = MAXH, col = col, cs = R.sideColour(side, N, mat, pal) }
  for _, r in ipairs(ranges or { { 0, N } }) do R.planSide(p, hq, mat, pos, nrm, vmap, r[1], r[2]) end
  return pos, col, p.cs
end
local INS = R.INSET
local FAR = N * SQ - INS
local function isOuter(side, x, y)
  if side == 'S' then return math.abs(y - INS) < 1e-3 end
  if side == 'N' then return math.abs(y - FAR) < 1e-3 end
  if side == 'W' then return math.abs(x - INS) < 1e-3 end
  return math.abs(x - FAR) < 1e-3
end
for _, side in ipairs(R.SIDES) do
  local mat = lineMat(side)
  local pos, col, cs = plan(side, mat)
  local leftovers, alphaOk, hOk, cOk, rOk, collOk, roadOk, fadeSeen = 0, true, true, true, true, true, true, false
  for k = 0, nv - 1 do
    if col[k] == BAD then leftovers = leftovers + 1 end
    if floor(col[k] / 16777216) ~= 255 then alphaOk = false end
  end
  for s = 0, N - 1 do
    local _, _, im, isReal = R.slotSource(side, s, N)
    local m = mat[im]
    local hole = not isReal or m == 255
    local road = not hole and pal.road[m]
    local ci = road and cs.G or pal.col[m]
    local co = road and cs.G or cs.F
    local quads = { { R.quadIndex(s, 0, N), 'h' }, { R.quadIndex(s, 1, N), 'c' } }
    if s == 0 or s == N - 1 then quads[3] = { R.quadIndex(s, 2, N), 'r' } end
    for _, qq in ipairs(quads) do
      local q, kind = qq[1], qq[2]
      for c = 0, 3 do
        local k = 4 * q + c
        local got = col[k]
        local outer = isOuter(side, pos[3 * k], pos[3 * k + 1])
        if hole then
          if got ~= cs.F then collOk = false end
        elseif kind == 'h' then
          if got ~= (outer and co or ci) then hOk = false end
          if not road and outer ~= true and got ~= cs.F then fadeSeen = true end
        elseif kind == 'c' then
          if not outer or got ~= (road and cs.dG or cs.dF) then cOk = false end
        else
          local want = outer and (road and cs.dG or cs.dF) or (road and cs.dG or pal.dcol[m])
          if got ~= want then rOk = false end
        end
        if road and kind == 'h' and got ~= cs.G then roadOk = false end
      end
    end
  end
  T.check(leftovers == 0, side .. ': every vertex written (' .. leftovers .. ' left at the fill)')
  T.check(alphaOk, side .. ': alpha 255')
  T.check(hOk and fadeSeen, side .. ': ring square inner = neighbour colour, outer = far (fade)')
  T.check(cOk, side .. ': curtain = 85 % of the outer colour, on the outer edge')
  T.check(rOk, side .. ': return curtains 85 % of inner / outer')
  T.check(collOk, side .. ': collapsed slots far everywhere')
  T.check(roadOk, side .. ': road slots grey on both edges')
  -- spot checks by value
  local qh = R.quadIndex(205, 0, N)
  local r, g, b = unpack4(col[4 * qh])
  T.check(r == cs.grey and g == cs.grey and b == cs.grey, side .. ': the road crossing is neutral grey')
  local q4 = R.quadIndex(405, 0, N)
  local found = false
  for c = 0, 3 do if col[4 * q4 + c] == pal.col[ID.sand] then found = true end end
  T.check(found, side .. ': sand slot shows sand at its inner edge')
  -- deterministic bytes: a second run and a range split give the same colours
  local blob = ffi.string(col, 4 * nv)
  local _, col2 = plan(side, mat)
  local _, col3 = plan(side, mat, { { 0, 1 }, { 1, 97 }, { 97, 300 }, { 300, 301 }, { 301, N } })
  T.check(ffi.string(col2, 4 * nv) == blob and ffi.string(col3, 4 * nv) == blob, side .. ': same bytes, any split')
end

------------------------------------------------------------------------------------------
-- keys and names
local mat0 = lineMat('S')
local k1 = R.sideKey(N, SQ, MAXH, hq, mat0, R.palette(NAMES).key)
T.check(k1 == R.sideKey(N, SQ, MAXH, hq, mat0, R.palette(NAMES).key), 'key: equal inputs, equal key')
T.check(k1:sub(1, 3) == 'f' .. R.FORMAT .. '|' and R.FORMAT == 2, 'key starts with the format')
local other = { 'bngEarthGroundSnow' }
for i = 2, #NAMES do other[i] = NAMES[i] end
T.check(R.sideKey(N, SQ, MAXH, hq, mat0, R.palette(other).key) ~= k1, 'key: same bytes, another listing: other key')
T.check(R.sideKey(N, SQ, MAXH, hq, mat0) ~= k1, 'key: no palette is another key')
T.check(R.poolPath('S', 'a'):match('/rim_f2_S_a%.cdae$') and R.poolPath('E', 'b'):match('/rim_f2_E_b%.cdae$'),
  'pool names rim_f2_<side>_<a|b>')
T.check(R.MATERIAL == 'bngEarthRim2', 'material renamed')

------------------------------------------------------------------------------------------
-- end to end: the colours in the written shape, the .ter's own listing, old files / material never used
local TPL = C.TPL_DIR
local sc = J.decode(C.readReal(TPL .. 'rim_' .. N .. '.json'))
local POOL = R.POOL_DIR
local function put(vp, data) local f = assert(io.open(C.realOf(vp), 'wb')); f:write(data or 'old'); f:close() end
local function exists(vp) return FS:fileExists(vp) end
put(POOL .. 'rim_S_a.cdae'); put(POOL .. 'rim_N_b.cdae'); put(POOL .. 'rim_W_a.cdae.tmp')    -- format-1 leftovers
local oldMat = S.newObject('Material')
oldMat:setField('baseColorFactor', 0, '0.36 0.32 0.25 1')
oldMat:registerObject('bngEarthRim')                                                          -- format-1 material
local TER = '/temp/beamngEarth/s1/hm_1_0_0_7.ter'
local function mfn(i, j)
  if j == 0 or j == N - 1 or i == 0 or i == N - 1 then return 255 end
  if j == N - 2 and i >= 200 and i <= 215 then return ID.asphalt end    -- a road crossing the N edge
  if i < 100 then return ID.sand end
  return ID.grass
end
local function hfn(i, j) return 3000 + 5 * i + 3 * j end
C.writeTer(TER, N, hfn, mfn, NAMES)
local free = { try = function() return true end, charge = function() end }
R.init({ isRenderEnabled = function() return true end, inViewFrame = function() return false end, open = C.vopen,
  templateDir = TPL, readFile = C.readReal, decodeJson = J.decode })
local info = { terPath = TER, N = N, sq = SQ, x0 = -512, y0 = -512, zBase = -20, maxH = MAXH, session = 's1', aid = 1 }
R.onInstall(info)
C.sides(R, free, 4)
local statics = S.liveOf('TSStatic')
T.check(#statics == 4, 'built: four sides')
local namesOk, byPath = true, {}
for _, o in ipairs(statics) do
  local p = o.fields.shapeName
  if not p:match('/rim_f2_[SNWE]_[ab]%.cdae$') then namesOk = false end
  byPath[p] = o
end
T.check(namesOk, 'every shape a rim_f2_* pool path (no format-1 file loaded)')
local mats = S.liveOf('Material')
local newMat
for _, m in ipairs(mats) do if m.name == 'bngEarthRim2' then newMat = m end end
T.check(newMat and newMat.fieldsAtRegister.vertColor == '1' and newMat.fieldsAtRegister.baseColorFactor == '1 1 1 1',
  'material bngEarthRim2: vertColor on, base colour white')
T.check(oldMat.fields.vertColor == nil and S.objects[oldMat.id] == oldMat, 'the format-1 material untouched, not bound')
-- the N side's file: the road crossing grey, grass inner edge, the far colour outer
local nPath = R.poolPath('N', 'a')
local bytes = C.readReal(C.realOf(nPath))
T.check(bytes and #bytes == sc.fileLength, 'N side file written, template length')
if bytes then
  local function colAt(k)       -- template vertex k's colour in the file
    local at = sc.offsets.colors + 4 * sc.vmap[k + 1] + 1
    local r, g, b, a = bytes:byte(at, at + 3)
    return r + 256 * g + 65536 * b + 16777216 * a
  end
  local nmat = {}
  for i = 0, N - 1 do nmat[i] = mfn(i, N - 2) end
  local cs = R.sideColour('N', N, nmat, pal)
  local qr, qg = R.quadIndex(205, 0, N), R.quadIndex(300, 0, N)
  local ok = true
  for c = 0, 3 do if colAt(4 * qr + c) ~= cs.G then ok = false end end
  T.check(ok, 'file: N road crossing grey on all four corners')
  local inner, outer = 0, 0
  for c = 0, 3 do
    local v = colAt(4 * qg + c)
    if v == pal.col[ID.grass] then inner = inner + 1 elseif v == cs.F then outer = outer + 1 end
  end
  T.check(inner == 2 and outer == 2, 'file: grass slot two corners grass, two far')
  T.check(colAt(4 * R.quadIndex(300, 1, N)) == cs.dF, 'file: curtain 85 % of far')
  -- the whole colours blob equals a direct plan through the template's vmap
  local pos, col = plan('N', nmat, nil, sc.vmap)
  T.check(bytes:sub(sc.offsets.colors + 1, sc.offsets.colors + 4 * nv) == ffi.string(col, 4 * nv),
    'file colours blob = the plan through vmap')
end
-- the same content again: every side reused (no write); another listing, same bytes: written anew
local w0 = R.state().writes
R.onInstall(info)
C.sides(R, free, 4)
T.check(R.state().writes == w0 and R.state().reused >= 4, 'same .ter: sides reused, nothing written')
local TER2 = '/temp/beamngEarth/s1/hm_1_0_0_8.ter'
C.writeTer(TER2, N, hfn, mfn, other)
local info2 = {}
for k, v in pairs(info) do info2[k] = v end
info2.terPath = TER2
local r0 = R.state().reused
R.onInstall(info2)
C.sides(R, free, 4)
T.check(R.state().writes == w0 + 4 and R.state().reused == r0, 'same bytes, other listing: all four written anew')
-- the sweep takes the format-1 leftovers (rim_ prefix), keeps the held pool files
local before = {}
for _, o in ipairs(S.liveOf('TSStatic')) do before[#before + 1] = o.fields.shapeName end
local n = R.sweepPool()
T.check(not exists(POOL .. 'rim_S_a.cdae') and not exists(POOL .. 'rim_N_b.cdae')
  and not exists(POOL .. 'rim_W_a.cdae.tmp') and n >= 3, 'format-1 files swept (' .. n .. ')')
local held = true
for _, p in ipairs(before) do if not exists(p) then held = false end end
T.check(held and #before >= 4, 'held pool files kept (' .. #before .. ' objects: current + retired)')
-- the folder cannot be listed: the fallback names include format 1's
do
  put(POOL .. 'rim_E_b.cdae'); put(POOL .. 'rim_S_b.cdae.tmp')
  local ff = FS.findFiles
  FS.findFiles = nil
  R.sweepPool()
  FS.findFiles = ff
  T.check(not exists(POOL .. 'rim_E_b.cdae') and not exists(POOL .. 'rim_S_b.cdae.tmp'),
    'unlisted folder: format-1 names swept by the fallback')
  local held2 = true
  for _, p in ipairs(before) do if not exists(p) then held2 = false end end
  T.check(held2, 'unlisted folder: held pool files kept')
end
-- a .ter whose listing does not fit its file: the side fails (no rim), nothing raised out of step
local TER3 = '/temp/beamngEarth/s1/hm_1_0_0_9.ter'
C.writeTer(TER3, N, hfn, mfn, NAMES)
do
  local f = io.open(C.realOf(TER3), 'rb'); local d = f:read('*all'); f:close()
  d = d:sub(1, #d - 3)           -- the last name cut short
  f = io.open(C.realOf(TER3), 'wb'); f:write(d); f:close()
  T.check(not pcall(R.readTerLines, TER3, N, 'S', C.vopen, nil, nil, nil, nil, {}), 'cut listing raises')
  local ok = pcall(R.readTerLines, TER3, N, 'S', C.vopen)
  T.check(ok, 'without names the lines still read')
end
local nm = {}
R.readTerLines(TER, N, 'W', C.vopen, 0, 10, nil, nil, nm)
T.check(#nm == #NAMES and nm[1] == NAMES[1] and nm[#NAMES] == NAMES[#NAMES], 'listing read from the .ter itself')
-- listing count boundaries: 255 names read whole; a declared count past 255 rejected as declared (never cut to 255),
-- whether 255 or 256 entries follow; the side fails with that reason in the log
do
  local many = {}
  for k = 1, 256 do many[k] = 'bngEarthGroundX' .. k end
  local function terWith(path, names, count)
    C.writeTer(path, N, hfn, mfn, names)
    if count then
      local f = io.open(C.realOf(path), 'rb'); local d = f:read('*all'); f:close()
      local at = 5 + 3 * N * N        -- the u32 count after the header, heights and layer map
      d = d:sub(1, at) .. string.char(count % 256, floor(count / 256) % 256, 0, 0) .. d:sub(at + 5)
      f = io.open(C.realOf(path), 'wb'); f:write(d); f:close()
    end
  end
  local T255, T256a, T256b = '/temp/beamngEarth/s1/hm_1_0_0_10.ter', '/temp/beamngEarth/s1/hm_1_0_0_11.ter',
    '/temp/beamngEarth/s1/hm_1_0_0_12.ter'
  local first255 = {}
  for k = 1, 255 do first255[k] = many[k] end
  terWith(T255, first255)
  local got = {}
  local ok = pcall(R.readTerLines, T255, N, 'S', C.vopen, nil, nil, nil, nil, got)
  T.check(ok and #got == 255 and got[1] == many[1] and got[255] == many[255], '255 names: read whole')
  terWith(T256a, first255, 256)          -- 256 declared, 255 complete entries
  local ok2, err2 = pcall(R.readTerLines, T256a, N, 'S', C.vopen, nil, nil, nil, nil, {})
  T.check(not ok2 and tostring(err2):find('declares 256 materials', 1, true) ~= nil,
    '256 declared, 255 complete: rejected by count (' .. tostring(err2) .. ')')
  terWith(T256b, many)                   -- 256 declared, 256 complete entries (fits the file): still rejected
  local ok3, err3 = pcall(R.readTerLines, T256b, N, 'S', C.vopen, nil, nil, nil, nil, {})
  T.check(not ok3 and tostring(err3):find('declares 256 materials', 1, true) ~= nil, '256 complete names: rejected')
  local ok4, err4 = pcall(R.readTerLines, TER3, N, 'S', C.vopen, nil, nil, nil, nil, {})
  T.check(not ok4 and tostring(err4):find('does not fit', 1, true) ~= nil, 'truncated listing: does not fit')
  -- end to end: the generation fails with the reason logged, no rim object for it
  local logs = {}
  R.init({ isRenderEnabled = function() return true end, inViewFrame = function() return false end, open = C.vopen,
    templateDir = TPL, readFile = C.readReal, decodeJson = J.decode,
    log = function(_, _, m) logs[#logs + 1] = m end })
  local bi = {}
  for k, v in pairs(info) do bi[k] = v end
  bi.terPath = T256a
  local ab0 = R.state().abandoned
  R.onInstall(bi)
  C.sides(R, free, 4)
  local logged = false
  for _, m in ipairs(logs) do if m:find('declares 256 materials', 1, true) then logged = true end end
  T.check(logged and R.state().abandoned > ab0, 'a 256-count listing: the side fails, reason logged')
  T.check(not R._rimPending and #S.liveOf('TSStatic') == 0, 'nothing pending, no rim object left after the failed listing')
end
R.clear(true)
T.check(S.calls.reloadCollision == nil, 'never reloads collision')
C.cleanup()
T.done('test_rimskirt_colour')
