-- Terrain rim skirt (tq566): fills the terrain block's outer ring of holes (the .ter writer forces material 255 on rows
-- and columns 0 and N-1, native terrainblock.rs) with four draw-only TSStatics, one per side, so the far field never
-- shows through the gap at the block's edge.
--
-- Each side is a copy of a prebuilt template (tools/make_rim_template.py: rim_<N>.cdae + rim_<N>.json) with its
-- vertices, UVs, colours, normals and bounds written in place: no mesh is built here. Colour (format 2, tq566-rimcolour):
-- the block photo's edge samples when present (terraincache.write_photo), on one small sRGB map shared
-- by all four sides, with the same vertex colours kept for a failed map write. Without photo samples use
-- per slot the neighbouring square's ground colour (GROUND_RGB by the .ter's own material names) fading to the side's
-- mean ground colour at the outer edge, both desaturated RIM_DESAT_PCT % toward their luma, the curtain 15 % darker;
-- roads a neutral grey (see M.palette, M.sideColour).
-- Per slot along a side: the ring square (following the adjacent slope when the photo carries edge colours, inset
-- INSET m), a curtain down to zBase - DROP on the outer edge, and on S/N slots 0 and N-1 a return curtain facing W/E.
-- A slot whose neighbouring real square is a hole (material 255), and W/E slots 0 and N-1 (the corners belong to
-- S/N), collapse to one point.
--
-- Collision: none ever. collisionType None (a None TSStatic never collides: probe 2026-12-17), and nothing here calls
-- be:reloadCollision or touches Forest.
-- Flag off: core never requires this module (PART 2 wiring), so nothing here runs, allocates or touches files. The
-- module allocates nothing at load: ffi buffers, templates and the material come with the first piece.
-- Disk: one 32 KiB DDS (+ a replacement during a swap) and 8 pooled shapes in POOL_DIR.
-- clear(true) (level end, setting off) and sweepPool (setting on) delete them, so nothing stays between runs but a crash's, swept at the next turn-on; a file
-- that cannot be deleted stays counted in the bound. Volume: ~3.8 MB per block load at N = 2048 (4 sides), ~160 MB per
-- 8-minute drive over the same 8 files; footprint <= ~8.6 MB.
--
-- Core wires it through init(ctx) and the event functions (onInstall / onAnchor / onLoadFail / setShown / step /
-- clear); see M.init for the ctx fields.
local ffi = require('ffi')
local M = {}

M.KIND = 'rim'                -- governor unit kind of one unit of a side's build (buildSide; governor.lua PRIOR rim)
M.DELETE_KIND = 'delete'      -- the retired objects' deletes
M.MATERIAL = 'bngEarthRim2'  -- (format 2, vertex colours: renamed so the format-1 flat material never binds)
M.VERSION_WORD = 0x007C001F   -- cdae.VERSION_WORD
M.FORMAT = 2                  -- sidecar format (make_rim_template.FORMAT; 2: vertex colours)
M.INSET = 0.01                -- m: the outer edge inside the block's edge
M.DROP = 8                    -- m: the curtain's bottom below zBase
M.HOLE = 255
M.SIDES = { 'S', 'N', 'W', 'E' }
-- The optional cut banks share the same ownership, visibility and write budgets.
-- They use their own material and never occupy a row in the rim atlas.
local PARTS = { 'S', 'N', 'W', 'E', 'banks' }
M.SIZES = { [512] = true, [1024] = true, [2048] = true }
M.TEMPLATE_DIR = '/levels/beamng_earth/art/shapes/beamngEarth/rim/'
M.POOL_DIR = '/temp/beamngEarth/rim/'
M.COLOR = '1 1 1 1'           -- baseColorFactor: the vertex colours carry the ground's colour
-- The .ter a rim reads: /temp/beamngEarth/<session>/<name>, the session folder the install's own (info.session), the
-- name the server's terrain grammar (earthd.py hm_stem + block_names: hm_<aid>_<cx>_<cy>_<serial>.ter) or core's rewet
-- copy of one (_rewetBlock: <stem>_wet.ter).
M.TER_DIR = '/temp/beamngEarth/'
M.TER_NAMES = { '^hm_%d+_%-?%d+_%-?%d+_%d+%.ter$', '^hm_%d+_%-?%d+_%-?%d+_%d+_wet%.ter$' }
M._rimPending = false         -- cached: work waits (core's beginFrame demand; ctx.onPending mirrors it)
-- Disk caps (tq566 owner requirement: no ~150 MB of placeholder churn per drive). The pool is 10 fixed paths (4 sides + banks x
-- a/b, overwritten in place), so its footprint is at most 10 files + one .tmp (<10 MB at N = 2048).
-- MAX_POOL_BYTES is the enforced backstop (a write that would pass it is refused); the write rate is capped too: a side
-- whose content equals the retired generation's same side reuses that object (no write), and past WRITE_CAP_BYTES in the
-- last WRITE_WINDOW_MS the queued sides wait (deferred, never dropped; state().deferring).
M.MAX_POOL_BYTES = 50 * 1024 * 1024
M.WRITE_WINDOW_MS = 60000
M.WRITE_CAP_BYTES = 40 * 1024 * 1024

local max, min, sqrt, floor = math.max, math.min, math.sqrt, math.floor
local INF = math.huge

------------------------------------------------------------------------------------------
-- index math (pure)

-- Height samples are clamped to the real vertex lines [1, N-1], material samples to the real squares [1, N-2].
function M.clampH(i, N) return max(1, min(N - 1, i)) end
function M.clampM(i, N) return max(1, min(N - 2, i)) end

-- The .ter lines a side reads: axis ('row': j fixed, i varies; 'col'), the height line, the material line.
function M.lines(side, N)
  if side == 'S' then return 'row', 1, 1 end
  if side == 'N' then return 'row', N - 1, N - 2 end
  if side == 'W' then return 'col', 1, 1 end
  if side == 'E' then return 'col', N - 1, N - 2 end
  error('rimskirt: bad side ' .. tostring(side))
end

-- Slot s (0..N-1) of a side: its two height samples and its material sample (indices along the side's lines), and
-- whether it is real (false: a W/E padding slot, always collapsed).
function M.slotSource(side, s, N)
  if side == 'S' or side == 'N' then return M.clampH(s, N), M.clampH(s + 1, N), M.clampM(s, N), true end
  if s < 1 or s > N - 2 then
    local k = M.clampM(s, N)
    return k, k + 1, k, false
  end
  return s, s + 1, s, true
end

function M.isHole(mat) return mat == M.HOLE end

-- Template quads (make_rim_template.quads): slot-major, h (0) and c (1) per slot, r (2) at slots 0 and N-1.
function M.quadCount(N) return 2 * N + 2 end
function M.quadIndex(s, kind, N)
  if s == 0 then return kind end
  if kind == 2 and s ~= N - 1 then error('rimskirt: no return quad at slot ' .. s) end
  return 3 + 2 * (s - 1) + kind
end

------------------------------------------------------------------------------------------
-- colour (pure, integers only: the bytes are the same on every host)

-- The ground stand-in's aerial-photo tones per terrain material name, sRGB 0-255: a copy of server/l0roads.py
-- GROUND_RGB (test_rimskirt_colour checks the two tables are equal). The terrain materials carry no colour of their
-- own (the photo does; the detail textures are zero-mean), so this is the rim's colour source.
M.GROUND_RGB = {
  bngEarthGroundAsphalt = { 78, 78, 80 }, bngEarthGroundGrass = { 92, 106, 64 },
  bngEarthGroundDusty = { 156, 141, 112 }, bngEarthGroundLoose = { 146, 136, 118 },
  bngEarthGroundRock = { 122, 118, 110 }, bngEarthGroundSnow = { 232, 236, 240 },
  bngEarthGroundMud = { 96, 88, 72 }, bngEarthGroundCobble = { 116, 110, 102 },
  bngEarthGroundLawn = { 88, 112, 62 }, bngEarthGroundGolfRough = { 86, 108, 58 },
  bngEarthGroundGolfFairway = { 96, 128, 66 }, bngEarthGroundGolfGreen = { 100, 136, 70 },
  bngEarthGroundGolfBunker = { 214, 200, 160 }, bngEarthGroundBush = { 62, 70, 42 },
  beamngEarthDirt = { 126, 118, 102 },
}
-- Terrain materials GROUND_RGB has no entry for, by the material they look like (same texture or the same kind of
-- ground): sand = the bunker's sand, forest floor = the bush's, brick = cobble, crop = dirt, dry grass = dusty.
-- Anything else (and ids past the .ter's listing): dirt, as the server's ground_palette falls back.
M.GROUND_ALIAS = {
  bngEarthGroundSand = 'bngEarthGroundGolfBunker', bngEarthGroundForest = 'bngEarthGroundBush',
  bngEarthGroundBrick = 'bngEarthGroundCobble', bngEarthGroundCrop = 'beamngEarthDirt',
  bngEarthGroundDryGrass = 'bngEarthGroundDusty',
}
-- Paved ground (server/surface.py groundmodel ASPHALT_OLD): drawn grey, not its own (dark) tone (M.sideColour)
M.ROAD = { bngEarthGroundAsphalt = true, bngEarthGroundPavers = true }
M.DIRT = 'beamngEarthDirt'
M.CURTAIN_PCT = 85            -- the curtains' shade: 85 % of the colour above them
-- The rim's own desaturation (integer percent, 0 = GROUND_RGB as is, 100 = grey): each channel of a ground colour moves
-- this far toward the colour's integer luma (M.luma). GROUND_RGB is only the server's stand-in; the real terrain takes
-- its colour from the aerial photo, paler than the stand-in's grass (in game, vulkan, 2026-12-17: the strip olive green
-- against beige ground). Applied to the inner (neighbour) colours when the palette is built and to the side's mean
-- (M.sideColour), never to the road grey; part of the palette key. Tuned from in-game pairs: change only this number.
M.RIM_DESAT_PCT = 40

local function pack(r, g, b) return r + 256 * g + 65536 * b + 4278190080 end    -- RGBA bytes, alpha 255 (uint32 LE)
function M.dark(c) return floor((c * M.CURTAIN_PCT + 50) / 100) end
M._pack = pack
-- integer luma, Rec. 709 weights (Y = (54 R + 183 G + 19 B) / 256, round half up); a grey (r = g = b) is its own luma
function M.luma(r, g, b) return floor((54 * r + 183 * g + 19 * b + 128) / 256) end
-- (r, g, b) desaturated pct % toward its luma: c' = (c (100 - pct) + Y pct) / 100, round half up (all terms
-- non-negative integers: exact). c' lies between c and Y, so stays 0..255; pct 0 gives (r, g, b) back, a grey stays.
function M.desat(r, g, b, pct)
  local y, k = M.luma(r, g, b), 100 - pct
  return floor((r * k + y * pct + 50) / 100), floor((g * k + y * pct + 50) / 100), floor((b * k + y * pct + 50) / 100)
end

-- names: the .ter's own material listing (1-based Lua list: names[id + 1]). Returns the palette for ids 0..255:
-- { r, g, b (0-based arrays: GROUND_RGB as resolved, the side mean's input), road (bool), col / dcol (packed RGBA of
-- the colour desaturated RIM_DESAT_PCT %, and its curtain shade), desat (the percent used), key (RIM_DESAT_PCT and
-- CURTAIN_PCT, then every id's resolved r, g, b, road: the content key's colour part, so output made with other
-- constants is never reused) }.
function M.palette(names)
  names = names or {}
  local pct = M.RIM_DESAT_PCT
  assert(type(pct) == 'number' and pct == floor(pct) and pct >= 0 and pct <= 100, 'RIM_DESAT_PCT')
  local p = { r = {}, g = {}, b = {}, road = {}, col = {}, dcol = {}, desat = pct }
  local ch = string.char
  local kb = { ch(pct, M.CURTAIN_PCT) }
  local dirt = M.GROUND_RGB[M.DIRT]
  for id = 0, 255 do
    local nm = id < 255 and names[id + 1] or nil
    local c = nm and (M.GROUND_RGB[nm] or M.GROUND_RGB[M.GROUND_ALIAS[nm] or '']) or dirt
    local r, g, b = c[1], c[2], c[3]
    p.r[id], p.g[id], p.b[id] = r, g, b
    p.road[id] = (nm and M.ROAD[nm]) and true or false
    local dr, dg, db = M.desat(r, g, b, pct)
    p.col[id] = pack(dr, dg, db)
    p.dcol[id] = pack(M.dark(dr), M.dark(dg), M.dark(db))
    kb[#kb + 1] = ch(r, g, b, p.road[id] and 1 or 0)
  end
  p.key = table.concat(kb)
  return p
end

-- A side's colours (computed in its first plan unit): mean = the integer mean (round half up) of the palette's
-- GROUND_RGB colours of its real, non-hole, non-road slots in slot order (none: dirt); far = mean desaturated as the
-- palette's (pal.desat %), every outer corner's colour, so the outer edge is one tone along the whole side (the block
-- next door meets the same far field); road = a neutral grey at the mean's brightness (M.luma, not desaturated: it is
-- grey already): a road crossing the edge continues grey to the outer edge instead of printing a dark asphalt bar (78)
-- or a brown one. Returns { pal, mean, rgb (far), grey, F, dF, G, dG } (F..dG packed RGBA).
function M.sideColour(side, N, mat, pal)
  local sr, sg, sb, n = 0, 0, 0, 0
  local pr, pg, pb, road, hole = pal.r, pal.g, pal.b, pal.road, M.HOLE
  local ns = side == 'S' or side == 'N'
  -- (slots in order, their material samples as M.slotSource: S / N slots 0..N-1 clamped to [1, N-2]; W / E real
  -- slots 1..N-2)
  for s = ns and 0 or 1, ns and N - 1 or N - 2 do
    local m = mat[s < 1 and 1 or s > N - 2 and N - 2 or s]
    if m ~= hole and not road[m] then
      sr, sg, sb, n = sr + pr[m], sg + pg[m], sb + pb[m], n + 1
    end
  end
  local fr, fg, fb
  if n == 0 then
    local d = M.GROUND_RGB[M.DIRT]
    fr, fg, fb = d[1], d[2], d[3]
  else
    fr, fg, fb = floor((2 * sr + n) / (2 * n)), floor((2 * sg + n) / (2 * n)), floor((2 * sb + n) / (2 * n))
  end
  local y = M.luma(fr, fg, fb)
  local dy = M.dark(y)
  local mr, mg, mb = fr, fg, fb
  fr, fg, fb = M.desat(fr, fg, fb, pal.desat)
  return { pal = pal, mean = { mr, mg, mb }, rgb = { fr, fg, fb }, grey = y, F = pack(fr, fg, fb),
    dF = pack(M.dark(fr), M.dark(fg), M.dark(fb)), G = pack(y, y, y), dG = pack(dy, dy, dy) }
end

------------------------------------------------------------------------------------------
-- Read just the fixed header and four pairs of 3 KiB RGB lines, once per build. Restrict the base
-- to the installed .ter's own block and session, including a rewet and a later photo revision.
local function photoHeader(f)
  local width
  local head = f:read(2)
  if head == '\255\216' then
    local tag = f:read(4)
    if tag == '\255\224\0\16' then
      local jfif = f:read(14)
      if not jfif or jfif:sub(1, 4) ~= 'JFIF' then return end
      tag = f:read(4)
    end
    if tag == '\255\239\48\10' then width = 3072
    elseif tag == '\255\239\96\10' then width = 6144
    else return end
  elseif head == '\137P' then
    if f:read(6) ~= 'NG\r\n\26\n' or f:read(8) ~= '\0\0\0\13IHDR' then return end
    f:read(17)
    local tag = f:read(8)
    if tag == '\0\0\48\8bnER' then width = 3072
    elseif tag == '\0\0\96\8bnER' then width = 6144
    else return end
  else return end
  if f:read(8) ~= (width == 6144 and 'BNERIM02' or 'BNERIM01') then return end
  local edges = {}
  for _, side in ipairs(M.SIDES) do
    local line = f:read(width)
    if not line or #line ~= width then return end
    edges[side] = line
  end
  return edges
end

function M.readPhoto(base, ter, session, open)
  if type(base) ~= 'string' or #base > 256 or not M.validTerPath(ter, session) then return end
  local stem = ter:match('^(.+/hm_%d+_%-?%d+_%-?%d+_)')
  if not stem or base:sub(1, #stem) ~= stem then return end
  local name, ext = base:sub(#stem + 1):match('^(base[%w_]*)%.(%a+)$')
  if (ext ~= 'jpg' and ext ~= 'png') or not (name == 'base' or name == 'base_q'
      or name:match('^base_[rg]%d+$')) then return end
  local f = (open or io.open)(base, 'rb')
  if not f then return end
  local ok, edges = pcall(photoHeader, f)
  f:close()
  if ok then return edges end
end

local function edgeColour(line, i, N)
  local at = 1 + 3 * min(1023, floor(i * 1024 / N))
  return pack(line:byte(at, at + 2))
end

-- Two adjacent scanlines per side. A single mip keeps filtering within a side even at
-- grazing angles. DX10 R8G8B8A8_UNORM_SRGB (29), texture2D (3), pitch 4096.
-- Stored in the rim pool only while needed. No full terrain texture decode or upload.
function M.edgeDDS(edges)
  local header = ffi.new('uint32_t[37]')
  header[0], header[1], header[2] = 0x20534444, 124, 0x100F
  header[3], header[4], header[5], header[7] = 8, 1024, 4096, 1
  header[19], header[20], header[21], header[27] = 32, 4, 0x30315844, 0x1000
  header[32], header[33], header[35] = 29, 3, 1
  -- Both formats use the same UV layout. A cached single-line photo
  -- can refresh to a paired photo without rebuilding any geometry.
  local pixels = ffi.new('uint32_t[8192]')
  for row, side in ipairs(M.SIDES) do
    local line = edges[side]
    assert(#line == 3072 or #line == 6144, 'rim scanline size')
    local rgb = ffi.cast('const uint8_t*', line)
    local base = (row - 1) * 2048
    for i = 0, #line / 3 - 1 do
      local at = 3 * i
      pixels[base + i] = pack(rgb[at], rgb[at + 1], rgb[at + 2])
    end
    if #line == 3072 then ffi.copy(pixels + base + 1024, pixels + base, 4096) end
  end
  return ffi.string(header, 148) .. ffi.string(pixels, 32768)
end

-- The template already has a full UV0 stream. Its mapping depends only on the
-- side and template, so compute it once. Sample row centres and clamp at the ends
-- to avoid wrapping to the opposite corner. Corner order matches planSide.
function M.edgeUV(t, side)
  t.uv = t.uv or {}
  if t.uv[side] then return t.uv[side] end
  local N, vmap, v = t.N, t.vmap
  assert(M.SIZES[N] and t.nv == 4 * M.quadCount(N), 'rim UV size')
  for i, name in ipairs(M.SIDES) do if side == name then v = (2 * i - 1.5) / 8 end end
  local uv = ffi.new('float[?]', t.nv * 2)
  local function put(k, u)
    local j = 2 * (vmap and vmap[k + 1] or k)
    uv[j], uv[j + 1] = u, v
  end
  local function quad(q, a, b, c, d)
    local k = 4 * q
    put(k, a); put(k + 1, b); put(k + 2, c); put(k + 3, d)
  end
  local function inner(k)
    uv[2 * (vmap and vmap[k + 1] or k) + 1] = v + 0.125
  end
  for i = 0, N - 1 do
    local a, b = max(0.5 / 1024, i / N), min(1023.5 / 1024, (i + 1) / N)
    local top = M.quadIndex(i, 0, N)
    if side == 'S' or side == 'N' then quad(top, a, b, b, a)
    else quad(top, a, a, b, b) end
    -- Only the two top vertices touching the driveable block use
    -- the inner line. The outside curtain stays on the outer row.
    local k = top * 4
    if side == 'S' then inner(k + 2); inner(k + 3)
    elseif side == 'N' then inner(k); inner(k + 1)
    elseif side == 'W' then inner(k + 1); inner(k + 2)
    else inner(k); inner(k + 3) end
    if side == 'S' or side == 'E' then quad(top + 1, a, b, b, a)
    else quad(top + 1, b, a, a, b) end
    if i == 0 or i == N - 1 then
      local u = i == 0 and a or b
      quad(top + 2, u, u, u, u)
    end
  end
  t.uv[side] = ffi.string(uv, t.nv * 8)
  return t.uv[side]
end

-- plan (pure): one side's corners, in the block's local frame (x - x0, y - y0, z - zBase)

-- Writes template quad q's corners a, b, c, d (CCW from its front) and its face normal into pos / nrm (0-based float
-- arrays, 3 per stored vertex; vmap: 1-based Lua list, template vertex k -> stored index, nil = identity). No table per
-- quad (tq566 split: the old 12-value list was 336 KB of garbage per side at N = 1024); same stores, same order.
local function putVert(pos, nrm, vmap, k, x, y, z, nx, ny, nz)
  local s = vmap and vmap[k + 1] or k
  pos[3 * s], pos[3 * s + 1], pos[3 * s + 2] = x, y, z
  nrm[3 * s], nrm[3 * s + 1], nrm[3 * s + 2] = nx, ny, nz
end
-- A photo strip is part of the hillside. Light its lip and curtain like the adjacent
-- ground, even when the geometrical face is vertical. Use the same normals for the lip and curtain.
local function slope(side, sq, scale, hq, ia, ib)
  local inner = hq.inner
  local along = (hq[ia] - hq[ib]) * scale / sq
  local across = ((inner[ia] - hq[ia]) + (inner[ib] - hq[ib])) * 0.5 * scale / sq
  -- The second scanline is always one sample west or south of the lip's inner edge.
  local z = 1 / sqrt(1 + across * across + along * along)
  if side == 'S' or side == 'N' then return along * z, across * z, z end
  return across * z, along * z, z
end

local function putQuad(pos, nrm, vmap, q, ax, ay, az, bx, by, bz, cx, cy, cz, dx, dy, dz, nx, ny, nz)
  if not nx then
    local ux, uy, uz = bx - ax, by - ay, bz - az
    local vx, vy, vz = dx - ax, dy - ay, dz - az
    nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
    local l = sqrt(nx * nx + ny * ny + nz * nz)
    if l > 0 then nx, ny, nz = nx / l, ny / l, nz / l else nx, ny, nz = 0, 0, 1 end
  end
  local k = 4 * q
  putVert(pos, nrm, vmap, k, ax, ay, az, nx, ny, nz)
  putVert(pos, nrm, vmap, k + 1, bx, by, bz, nx, ny, nz)
  putVert(pos, nrm, vmap, k + 2, cx, cy, cz, nx, ny, nz)
  putVert(pos, nrm, vmap, k + 3, dx, dy, dz, nx, ny, nz)
end

local function collapseQuad(pos, nrm, vmap, q, x, y, z)
  putQuad(pos, nrm, vmap, q, x, y, z, x, y, z, x, y, z, x, y, z)
end

-- quad q's four corner colours (packed RGBA) into col (0-based uint32 array, one per stored vertex)
local function putCol(col, vmap, q, c0, c1, c2, c3)
  local k = 4 * q
  if vmap then
    col[vmap[k + 1]], col[vmap[k + 2]], col[vmap[k + 3]], col[vmap[k + 4]] = c0, c1, c2, c3
  else
    col[k], col[k + 1], col[k + 2], col[k + 3] = c0, c1, c2, c3
  end
end

-- A settled far selection can supply the actual outer line. Decode one
-- side in its governed read unit. Reject malformed data before any FFI
-- access and keep missing spans on the ordinary photo/grade fallback.
local hexDigit = {}
for i = 0, 15 do hexDigit[i + (i < 10 and 48 or 87)] = i end

function M.profile(data, N, sq, base)
  local count = N * sq / 2 + 1
  if type(data) ~= 'string' or (sq ~= 1 and sq ~= 2) or #data ~= 2 * (4 * count + 3072) then return end
  local z = ffi.new('float[?]', count + 768)
  local buf = ffi.cast('uint8_t*', z)
  for i = 0, #data / 2 - 1 do
    local a, b = data:byte(2 * i + 1, 2 * i + 2)
    a, b = hexDigit[a], hexDigit[b]
    if not a or not b then return end
    buf[i] = 16 * a + b
  end
  local line = {}
  for i = 2, N - 2 do
    local k = i * sq / 2
    local a, b = z[floor(k)], z[math.ceil(k)]
    if a > -16000 and a < 16000 and b > -16000 and b < 16000 then line[i] = (a + b) * 0.5 - base end
  end
  return line, ffi.string(z + count, 3072)
end

function M.matchEdge(edge, rgb)
  if not rgb or #edge ~= 6144 then return edge end
  local out = ffi.new('uint8_t[3072]')
  ffi.copy(out, rgb, 3072)
  for i = 0, 3069, 3 do
    if out[i] + out[i+1] + out[i+2] == 0 then
      out[i], out[i+1], out[i+2] = edge:byte(i+1, i+3)
    end
  end
  return ffi.string(out, 3072) .. edge:sub(3073)
end

-- Continue the last terrain square to the lip. A horizontal shelf exposes the
-- neighbouring tile's vertical skirt on rising ground. Limit sharp grade
-- changes and keep the shared corner vertices fixed on both incident sides.
local function border(hq, i, outer, scale, sq)
  if outer then return hq.inner[i] end
  -- Avoid doubling an isolated spike when extrapolating the missing
  -- north/east sample. Only extend a steep grade its neighbours support.
  local d = hq[i] - hq.inner[i]
  if math.abs(d) * scale > sq / 2 then
    local a, b = hq[i - 1] - hq.inner[i - 1], hq[i + 1] - hq.inner[i + 1]
    d = max(min(0, a, b), min(max(0, a, b), d))
  end
  return hq[i] + d
end

local function lip(hq, i, N, h, scale, sq, outer)
  if i <= 1 or i >= N - 1 then return h end
  local q
  -- The finest neighbouring tile samples the block's two-metre lattice.
  if sq == 1 and i % 2 == 1 then
    q = (border(hq, i - 1, outer, scale, sq) + border(hq, i + 1, outer, scale, sq)) * 0.5
  else
    q = border(hq, i, outer, scale, sq)
  end
  -- Never clip the measured south/west heights to an estimated grade.
  if outer then return q * scale end
  local rise = q * scale - h
  -- On rising N/E ground the far skirt can show through by up to two
  -- height quanta from rounding the three samples of a straight slope.
  -- Limit the overlap to a fraction of the rise and 1/16 of a square.
  if rise > 0 then rise = rise + min(2 * scale, rise * 0.25, sq / 16) end
  return max(0, min(65535 * scale, h + max(-3 * sq, min(3 * sq, rise))))
end

-- One side's geometry. p = { side, N, sq, maxH, col, cs, edge }; hq / mat: 0-based arrays along the side's height / material
-- line (.ter u16 samples, material bytes); heights z = hq * maxH / 65536 above zBase, in doubles (float32 on store).
-- col (optional): a uint32 array, one packed RGBA per stored vertex, written with the photo edge or cs (M.sideColour) for every vertex
-- of the range, collapsed ones included (the per-N buffer is shared: nothing stale stays). In palette mode the ring
-- square's inner corners take its neighbour's colour (pal), its outer corners the side's far colour, the curtain the
-- outer shade (dark), a return curtain dark(inner) to dark(outer); a road slot is grey on both edges; a collapsed slot
-- is far everywhere.
-- s0, s1: only slots [s0, s1) (default all; each slot writes only its own quads, so planning a side in ranges gives
-- the same buffers byte for byte). Returns (real slots drawn, slots collapsed) of the range.
function M.planSide(p, hq, mat, pos, nrm, vmap, s0, s1)
  local side, N, sq, scale = p.side, p.N, p.sq, p.maxH / 65536
  -- Align the whole perimeter, including the corner returns. Moving
  -- individual quads would open a crack at a missing span.
  local ins = p.aligned and 0 or M.INSET
  local zb, far = -M.DROP, N * sq - ins
  local real, collapsed = 0, 0
  local ns = side == 'S' or side == 'N'
  local outer = side == 'S' or side == 'W'
  local col, cs = p.col, p.cs
  local pcol, pdcol, proad = cs and cs.pal.col, cs and cs.pal.dcol, cs and cs.pal.road
  local cF, cdF, cG, cdG = cs and cs.F, cs and cs.dF, cs and cs.G, cs and cs.dG
  for s = s0 or 0, (s1 or N) - 1 do
    local ia, ib, im, isReal = M.slotSource(side, s, N)
    local ha, hb = hq[ia] * scale, hq[ib] * scale
    local m = mat[im]
    local hole = not isReal or M.isHole(m)
    local qh, qc = M.quadIndex(s, 0, N), M.quadIndex(s, 1, N)
    local qr = (s == 0 or s == N - 1) and M.quadIndex(s, 2, N) or nil
    local nx, ny, nz
    local oa, ob = ha, hb
    if p.edge and hq.inner and not hole then
      nx, ny, nz = slope(side, sq, scale, hq, ia, ib)
      -- A missing span or an implausible cliff (e.g. provisional
      -- grading far above the cut) keeps the bounded local estimate.
      local a, b = p.outer and p.outer[ia], p.outer and p.outer[ib]
      oa = a and math.abs(a - ha) <= 16 * sq and a or lip(hq, ia, N, ha, scale, sq, outer)
      ob = b and math.abs(b - hb) <= 16 * sq and b or lip(hq, ib, N, hb, scale, sq, outer)
    end
    if col then
      if p.edge then
        -- Both slots use the same colour at a shared vertex. Continue it down the curtain
        -- so there is no dark stripe at its lip, including where a road crosses the edge.
        local a, b = edgeColour(p.edge, s, N), edgeColour(p.edge, s + 1, N)
        if ns then putCol(col, vmap, qh, a, b, b, a)
        else putCol(col, vmap, qh, a, a, b, b) end
        if side == 'S' or side == 'E' then putCol(col, vmap, qc, a, b, b, a)
        else putCol(col, vmap, qc, b, a, a, b) end
        if qr then
          local c = s == 0 and a or b
          putCol(col, vmap, qr, c, c, c, c)
        end
      elseif hole then
        local f = cF
        putCol(col, vmap, qh, f, f, f, f)
        putCol(col, vmap, qc, f, f, f, f)
        if qr then putCol(col, vmap, qr, f, f, f, f) end
      else
        local ci, co, di, dO
        if proad[m] then ci, co, di, dO = cG, cG, cdG, cdG
        else ci, co, di, dO = pcol[m], cF, pdcol[m], cdF end
        -- (corner order as putQuad's below: o = outer edge, i = inner)
        if side == 'S' then putCol(col, vmap, qh, co, co, ci, ci)          -- o o i i
        elseif side == 'N' then putCol(col, vmap, qh, ci, ci, co, co)      -- i i o o
        elseif side == 'W' then putCol(col, vmap, qh, co, ci, ci, co)      -- o i i o
        else putCol(col, vmap, qh, ci, co, co, ci) end                     -- E: i o o i
        putCol(col, vmap, qc, dO, dO, dO, dO)
        if qr then
          if (side == 'S') == (s == 0) then putCol(col, vmap, qr, di, dO, dO, di)   -- S slot 0, N slot N-1: i o o i
          else putCol(col, vmap, qr, dO, di, di, dO) end                            -- S slot N-1, N slot 0: o i i o
        end
      end
    end
    if ns then
      local xa = s == 0 and ins or s * sq
      local xb = s == N - 1 and far or (s + 1) * sq
      local yi, yo = (side == 'S') and sq or (N - 1) * sq, (side == 'S') and ins or far
      if hole then
        collapsed = collapsed + 1
        collapseQuad(pos, nrm, vmap, qh, xa, yi, ha)
        collapseQuad(pos, nrm, vmap, qc, xa, yi, ha)
        if qr then collapseQuad(pos, nrm, vmap, qr, xa, yi, ha) end
      elseif side == 'S' then
        real = real + 1
        putQuad(pos, nrm, vmap, qh, xa, yo, oa, xb, yo, ob, xb, yi, hb, xa, yi, ha, nx, ny, nz)
        putQuad(pos, nrm, vmap, qc, xa, yo, zb, xb, yo, zb, xb, yo, ob, xa, yo, oa, nx, ny, nz)
        if s == 0 then        -- faces W
          putQuad(pos, nrm, vmap, qr, xa, yi, zb, xa, yo, zb, xa, yo, oa, xa, yi, ha, nx, ny, nz)
        end
        if s == N - 1 then    -- faces E (slot 0 == N-1 never: N >= 512)
          putQuad(pos, nrm, vmap, qr, xb, yo, zb, xb, yi, zb, xb, yi, hb, xb, yo, ob, nx, ny, nz)
        end
      else -- N
        real = real + 1
        putQuad(pos, nrm, vmap, qh, xa, yi, ha, xb, yi, hb, xb, yo, ob, xa, yo, oa, nx, ny, nz)
        putQuad(pos, nrm, vmap, qc, xb, yo, zb, xa, yo, zb, xa, yo, oa, xb, yo, ob, nx, ny, nz)
        if s == 0 then
          putQuad(pos, nrm, vmap, qr, xa, yo, zb, xa, yi, zb, xa, yi, ha, xa, yo, oa, nx, ny, nz)
        end
        if s == N - 1 then
          putQuad(pos, nrm, vmap, qr, xb, yi, zb, xb, yo, zb, xb, yo, ob, xb, yi, hb, nx, ny, nz)
        end
      end
    else
      local ya, yb = s * sq, (s + 1) * sq
      local xi, xo = (side == 'W') and sq or (N - 1) * sq, (side == 'W') and ins or far
      if hole then
        collapsed = collapsed + 1
        local y = min(max(ya, sq), (N - 1) * sq)
        collapseQuad(pos, nrm, vmap, qh, xi, y, ha)
        collapseQuad(pos, nrm, vmap, qc, xi, y, ha)
        if qr then collapseQuad(pos, nrm, vmap, qr, xi, y, ha) end
      elseif side == 'W' then
        real = real + 1
        putQuad(pos, nrm, vmap, qh, xo, ya, oa, xi, ya, ha, xi, yb, hb, xo, yb, ob, nx, ny, nz)
        putQuad(pos, nrm, vmap, qc, xo, yb, zb, xo, ya, zb, xo, ya, oa, xo, yb, ob, nx, ny, nz)
      else -- E
        real = real + 1
        putQuad(pos, nrm, vmap, qh, xi, ya, ha, xo, ya, oa, xo, yb, ob, xi, yb, hb, nx, ny, nz)
        putQuad(pos, nrm, vmap, qc, xo, ya, zb, xo, yb, zb, xo, yb, ob, xo, ya, oa, nx, ny, nz)
      end
    end
  end
  return real, collapsed
end

------------------------------------------------------------------------------------------
-- template (pure): validation and the patch writer

local f1  -- float[1], made with the first scalar
local function f32(x)
  f1 = f1 or ffi.new('float[?]', 1)
  f1[0] = x
  return f1[0]
end
-- msgpack float32 payload: big-endian (x86 / ARM64 hosts are little-endian: checked in validateTemplate)
local function be32(x)
  f32(x)
  return ffi.string(f1, 4):reverse()
end

local function u32le(s, at) -- at: 1-based
  local a, b, c, d = s:byte(at, at + 3)
  return a + 256 * (b + 256 * (c + 256 * d))
end

-- a little-endian float32 at 1-based at (no ffi: validation allocates nothing)
local function lef32(s, at)
  local a, b, c, d = s:byte(at, at + 3)
  local sign = d >= 128 and -1 or 1
  local e = (d % 128) * 2 + floor(c / 128)
  local m = (c % 128) * 65536 + b * 256 + a
  if e == 255 then return m == 0 and sign * INF or 0 / 0 end
  if e == 0 then return sign * m * 2 ^ -149 end
  return sign * (1 + m / 8388608) * 2 ^ (e - 127)
end

local function isInt(v, lo, hi) return type(v) == 'number' and v == floor(v) and v >= lo and v <= hi end
-- v (an integer 0..2^32-1) as msgpack packs an unsigned int (cdae.py _pack_int: fixint, uint8, uint16, uint32)
local function mpUint(v)
  local ch = string.char
  if v <= 0x7F then return ch(v) end
  if v <= 0xFF then return ch(0xCC, v) end
  if v <= 0xFFFF then return ch(0xCD, floor(v / 256), v % 256) end
  return ch(0xCE, floor(v / 16777216) % 256, floor(v / 65536) % 256, floor(v / 256) % 256, v % 256)
end

local SCALARS = { 'shapeRadius', 'tubeRadius', 'meshRadius' }
local TRIPLES = { shapeCenter = 3, meshCenter = 3, shapeBounds = 6, meshBounds = 6 }

-- Check a template (bytes) and its sidecar (decoded JSON) for block size N; error()s on anything wrong (call it in
-- pcall). Returns the prepared template { bytes, nv, patches (sorted by offset), vmap, pieces }. In parts (the rim's
-- governed units, buildSide): _tplBegin (sidecar, header, vmap, offsets), _tplVerts / _tplColors / _tplNorms over
-- vertex ranges (the blobs' contents), _tplFinish.
function M.validateTemplate(bytes, sc, N)
  local v = M._tplBegin(bytes, sc, N)
  M._tplVerts(v, 0, v.nv)
  M._tplColors(v, 0, v.nv)
  M._tplNorms(v, 0, v.nv)
  return M._tplFinish(v)
end

function M._tplBegin(bytes, sc, N)
  assert(ffi.abi('le'), 'rimskirt: big-endian host')
  assert(type(bytes) == 'string' and type(sc) == 'table', 'template or sidecar missing')
  assert(sc.format == M.FORMAT, 'sidecar format')
  assert(sc.N == N and M.SIZES[N], 'sidecar N ' .. tostring(sc.N) .. ' ~= block ' .. tostring(N))
  assert(sc.material == M.MATERIAL, 'material')
  local L = #bytes
  assert(sc.fileLength == L and L >= 8, 'file length')
  assert(sc.versionWord == M.VERSION_WORD and u32le(bytes, 1) == M.VERSION_WORD, 'version word')
  local nq = M.quadCount(N)
  local nv = 4 * nq
  assert(sc.nv == nv and sc.nq == nq, 'vertex count')
  local o, vmap = sc.offsets, sc.vmap
  assert(type(o) == 'table' and type(vmap) == 'table' and #vmap == nv, 'offsets / vmap')
  local seen, ident = {}, true
  for k = 1, nv do
    local v = vmap[k]
    assert(isInt(v, 0, nv - 1) and not seen[v], 'vmap is not a permutation')
    seen[v] = true
    if v ~= k - 1 then ident = false end
  end
  local patches = {}
  local function scalar(at, field, k)
    assert(isInt(at, 8, L - 5) and bytes:byte(at + 1) == 0xCA, field .. ' is not a float32 tag')
    patches[#patches + 1] = { at = at, len = 5, field = field, k = k }
  end
  for _, f in ipairs(SCALARS) do scalar(o[f], f, 0) end
  for f, n in pairs(TRIPLES) do
    assert(type(o[f]) == 'table' and #o[f] == n, f)
    for k = 1, n do scalar(o[f][k], f, k) end
  end
  for _, f in ipairs({ 'verts', 'tverts', 'colors', 'norms' }) do
    local el = f == 'colors' and 4 or f == 'tverts' and 8 or 12
    local blob = el * nv
    local at = o[f]
    -- cdae.MESH_VECTORS puts tverts directly after verts. The format-2 sidecar
    -- predates UV patching. Derive the offset and check its vector header too.
    if f == 'tverts' then at = o.verts + 12 * nv + #mpUint(nv) + 1 + (blob <= 65535 and 3 or 5) end
    assert(isInt(at, 8, L - blob), f .. ' blob out of range')
    -- its msgpack bin header (bin16 / bin32) states exactly this length
    local h       -- (the header's first byte, 1-based)
    if blob <= 0xFFFF then
      local hi, lo = bytes:byte(at - 1, at)
      assert(bytes:byte(at - 2) == 0xC5 and hi * 256 + lo == blob, f .. ' bin header')
      h = at - 2
    else
      local a, b, c, d = bytes:byte(at - 3, at)
      assert(bytes:byte(at - 4) == 0xC6 and ((a * 256 + b) * 256 + c) * 256 + d == blob, f .. ' bin header')
      h = at - 4
    end
    -- and the CDAE vector's count and element size before it (server/cdae.py _Stream.vector: n, size, data) are nv
    -- and this blob's element size, as the encoder packs them (smallest msgpack unsigned int)
    local pre = mpUint(nv) .. mpUint(el)
    assert(h > #pre and bytes:sub(h - #pre, h - 1) == pre, f .. ' vector count / element size')
    patches[#patches + 1] = { at = at, len = blob, field = f }
  end
  -- the embedded material: the shape's one material (numSequences 0, material count 1, then its name as a msgpack
  -- fixstr) is M.MATERIAL, in the file's tail (materials are the shape's last fields; their other fields are < 40
  -- bytes), not only the sidecar's word for it
  local mname = M.MATERIAL
  assert(#mname < 32, 'material name')
  assert(bytes:find('\0\1' .. string.char(0xA0 + #mname) .. mname, max(1, L - 63 - #mname), true),
    'embedded material is not ' .. mname)
  table.sort(patches, function(a, b) return a.at < b.at end)
  for i = 2, #patches do
    assert(patches[i].at >= patches[i - 1].at + patches[i - 1].len, 'patched fields overlap')
  end
  -- field identity (verts and norms have the same header and length): verts, colors, norms in the mesh's vector order
  -- (cdae.MESH_VECTORS), the verts blob through vmap exactly the generator's placeholder positions
  -- (make_rim_template.placeholder: quad q corner c at 2q + 0.375 + dx, 0.625 + dy, 0.125 + q / 4096, all exact in
  -- float32), the colors blob through vmap its placeholder colours, the norms blob unit vectors. Read in place: no
  -- buffer.
  assert(o.verts < o.colors and o.colors < o.norms, 'verts / colors / norms order')
  return { bytes = bytes, N = N, nv = nv, patches = patches, vmap = vmap, ident = ident, o = o }
end

-- vertices [k0, k1) of the verts blob: through vmap exactly the generator's placeholder positions
function M._tplVerts(v, k0, k1)
  local bytes, vmap, base = v.bytes, v.vmap, v.o.verts
  for k = k0, k1 - 1 do
    local q, c = floor(k / 4), k % 4
    local at = base + 12 * vmap[k + 1] + 1
    local dx, dy = (c == 1 or c == 2) and 1 or 0, c >= 2 and 1 or 0
    assert(lef32(bytes, at) == 2 * q + 0.375 + dx and lef32(bytes, at + 4) == 0.625 + dy
      and lef32(bytes, at + 8) == 0.125 + q / 4096, 'verts blob is not the template placeholder')
  end
end

-- vertices [k0, k1) of the colors blob: through vmap exactly the generator's placeholder colours
-- (make_rim_template.placeholder_colors: vertex k -> k % 251, floor(k / 251) % 251, 128, 255)
function M._tplColors(v, k0, k1)
  local bytes, vmap, base = v.bytes, v.vmap, v.o.colors
  for k = k0, k1 - 1 do
    local at = base + 4 * vmap[k + 1] + 1
    local r, g, b, a = bytes:byte(at, at + 3)
    assert(r == k % 251 and g == floor(k / 251) % 251 and b == 128 and a == 255,
      'colors blob is not the template placeholder')
  end
end

-- vertices [k0, k1) of the norms blob: unit vectors
function M._tplNorms(v, k0, k1)
  local bytes, base = v.bytes, v.o.norms
  for k = k0, k1 - 1 do
    local at = base + 12 * k + 1
    local x, y, z = lef32(bytes, at), lef32(bytes, at + 4), lef32(bytes, at + 8)
    assert(math.abs(x * x + y * y + z * z - 1) < 1e-3, 'norms blob is not unit normals')
  end
end

-- The prepared template; pieces: the constant bytes between the patched fields (cut once here, so a side's patch
-- copies none of them).
function M._tplFinish(v)
  local b, pieces, cur, defaultUV = v.bytes, {}, 1
  for _, p in ipairs(v.patches) do
    if p.len == 5 then
      pieces[#pieces + 1] = b:sub(cur, p.at + 1)            -- through the 0xca tag (0-based at)
      cur = p.at + 6
    else
      if p.field == 'tverts' then defaultUV = b:sub(p.at + 1, p.at + p.len) end
      pieces[#pieces + 1] = b:sub(cur, p.at)
      cur = p.at + p.len + 1
    end
  end
  pieces[#pieces + 1] = b:sub(cur)
  return { bytes = b, N = v.N, nv = v.nv, patches = v.patches, vmap = (not v.ident) and v.vmap or nil,
    pieces = pieces, defaultUV = defaultUV }
end

-- Bounds in parts (buildSide's units; M.bounds runs them all): lo / hi over stored vertices [k0, k1), the centre and
-- shape radius from them, the squared mesh radius over [k0, k1). Min / max only: any split gives the same values.
function M._lohi(pos, k0, k1, lo, hi)
  for k = k0, k1 - 1 do
    for a = 1, 3 do
      local v = pos[3 * k + a - 1]
      if v < lo[a] then lo[a] = v end
      if v > hi[a] then hi[a] = v end
    end
  end
end
function M._centre(lo, hi)
  local c, hr = {}, 0
  for a = 1, 3 do
    c[a] = f32(f32(lo[a] + hi[a]) * 0.5)
    local h = f32(f32(hi[a] - lo[a]) * 0.5)
    hr = hr + h * h
  end
  return c, sqrt(hr) * 1.000001 + 1e-4
end
function M._radius2(pos, k0, k1, c, mr)
  for k = k0, k1 - 1 do
    local dx, dy, dz = pos[3 * k] - c[1], pos[3 * k + 1] - c[2], pos[3 * k + 2] - c[3]
    local d = dx * dx + dy * dy + dz * dz
    if d > mr then mr = d end
  end
  return mr
end
local function radiusOf(mr2) return sqrt(mr2) * 1.000001 + 1e-4 end

-- Bounds of nv stored vertices (float32 values): lo, hi, centre (3 each), shape radius, mesh radius (both a hair
-- outward, so float32 rounding never culls the outermost vertex).
function M.bounds(pos, nv)
  local lo, hi = { INF, INF, INF }, { -INF, -INF, -INF }
  M._lohi(pos, 0, nv, lo, hi)
  local c, sr = M._centre(lo, hi)
  return lo, hi, c, sr, radiusOf(M._radius2(pos, 0, nv, c, 0))
end

-- The patched file as a list of strings (the template's pieces with the fields between them): pos / nrm (stored order,
-- nv * 3 floats each, ffi float arrays), col (stored order, nv uint32 RGBA little-endian; nil: the template's
-- placeholder colours, tests only) and the bounds written in. Written as is (M._replace takes the list): the file is
-- never one string here.
function M.patchParts(t, pos, nrm, lo, hi, c, sr, mr, col, uv)
  local val = {
    shapeRadius = sr, tubeRadius = sr, meshRadius = mr,
    shapeCenter = c, meshCenter = c,
    shapeBounds = { lo[1], lo[2], lo[3], hi[1], hi[2], hi[3] },
  }
  val.meshBounds = val.shapeBounds
  local parts, pieces, n = {}, t.pieces, 0
  for i, p in ipairs(t.patches) do
    parts[#parts + 1] = pieces[i]
    if p.len == 5 then
      local v = val[p.field]
      parts[#parts + 1] = be32(p.k > 0 and v[p.k] or v)
    elseif p.field == 'tverts' then
      parts[#parts + 1] = uv or t.defaultUV
    elseif p.field == 'colors' then
      parts[#parts + 1] = col and ffi.string(col, p.len) or t.bytes:sub(p.at + 1, p.at + p.len)
    else
      parts[#parts + 1] = ffi.string(p.field == 'verts' and pos or nrm, p.len)
    end
  end
  parts[#parts + 1] = pieces[#t.patches + 1]
  for i = 1, #parts do n = n + #parts[i] end
  assert(n == #t.bytes, 'patched length')
  return parts
end

-- The template's bytes with pos / nrm / col and the bounds written in, as one string (tests, tools).
function M.patchTemplate(t, pos, nrm, col, uv)
  local lo, hi, c, sr, mr = M.bounds(pos, t.nv)
  local out = table.concat(M.patchParts(t, pos, nrm, lo, hi, c, sr, mr, col, uv))
  assert(#out == #t.bytes, 'patched length')
  return out
end

------------------------------------------------------------------------------------------
-- .ter lines (validated before anything is read past the header)

-- session: the originating session (nil: any one session folder, readTerLines' own check after onInstall's).
function M.validTerPath(path, session)
  if type(path) ~= 'string' or #path > 256 or path:find('[%c\\]') or path:find('..', 1, true) then return false end
  if path:sub(1, #M.TER_DIR) ~= M.TER_DIR then return false end
  local sess, name = path:sub(#M.TER_DIR + 1):match('^([%w%-_]+)/([^/]+)$')
  if not sess or (session ~= nil and sess ~= session) then return false end
  for _, pat in ipairs(M.TER_NAMES) do
    if name:find(pat) then return true end
  end
  return false
end

-- (hq, mat): 0-based Lua arrays of side's height line (u16) and material line (bytes) from a v9 .ter of size N.
-- error()s on a bad path, header, size or short read (call it in pcall); the file is always closed.
-- j0, j1: only indices [j0, j1) along the side (default all; buildSide reads a W/E column in row ranges, one seek pair
-- per row: ~4 us a row in game, tq566 s5), into hq / mat when given (else new tables).
-- names (optional, a table): filled with the file's own material listing after the layer map (u32 count, then a
-- length byte and the name each; native terrainblock.rs block_write_ter), names[id + 1] = the name of local material id
-- (the material bytes are indices into this same file's listing; ids past 254 are never read: 255 is the hole). A
-- listing that does not fit the file, or declares more than 255 names, raises.
M.TER_LIST_MAX = 4 + 255 * 256  -- bytes of the listing read at most (255 names of 255 bytes)
-- When building W, also gather E in the same seeks. The two columns straddle a row boundary:
-- height N-1 then 0,1 of the next row, material N-2,N-1 then 0,1. Only the first W and last E stand alone.
-- hq.inner stores the previous scanline (height index minus one). At S/W this is the
-- actual hidden edge at 0, at N/E it is the interior sample for extrapolation.
-- W column 0 is already in the paired read. Only E column N-2 adds a sample.
function M.readTerLines(path, N, side, open, j0, j1, hq, mat, names, east)
  assert(M.validTerPath(path), 'ter path')
  assert(M.SIZES[N], 'N')
  j0, j1 = j0 or 0, j1 or N
  assert(isInt(j0, 0, N - 1) and isInt(j1, j0 + 1, N), 'ter range')
  local f = assert((open or io.open)(path, 'rb'), 'ter open')
  local ok, a, b = pcall(function()
    local head = f:read(5)
    assert(head and #head == 5 and head:byte(1) == 9 and u32le(head, 2) == N, 'ter header')
    local size = f:seek('end')
    local H, Mo = 5, 5 + 2 * N * N
    assert(size and size >= Mo + N * N + 4, 'ter size')
    local function seek(at) assert(f:seek('set', at) == at, 'ter seek') end   -- (every seek checked)
    local axis, hl, ml = M.lines(side, N)
    hq, mat = hq or {}, mat or {}
    if axis == 'row' then
      local n = j1 - j0
      seek(H + 2 * (hl * N + j0))
      local s = f:read(2 * n)
      assert(s and #s == 2 * n, 'ter short read')
      for i = 0, n - 1 do
        local lo, hi = s:byte(2 * i + 1, 2 * i + 2)
        hq[j0 + i] = lo + 256 * hi
      end
      if hq.inner then
        local row = hl - 1
        seek(H + 2 * (row * N + j0))
        local more = f:read(2 * n)
        assert(more and #more == 2 * n, 'ter short read')
        for i = 0, n - 1 do
          local lo, hi = more:byte(2 * i + 1, 2 * i + 2)
          hq.inner[j0 + i] = lo + 256 * hi
        end
      end
      seek(Mo + ml * N + j0)
      s = f:read(n)
      assert(s and #s == n, 'ter short read')
      for i = 0, n - 1 do mat[j0 + i] = s:byte(i + 1) end
    elseif east then
      assert(side == 'W', 'paired columns require W')
      local extra = hq.inner and 1 or 0
      if hq.inner then east.hq.inner = east.hq.inner or {} end
      for j = j0, j1 == N and N or j1 - 1 do
        local first, last = j == 0, j == N
        local hlen = (first or last) and 2 + 2 * extra or 6 + 2 * extra
        local mlen = (first or last) and 1 or 4
        seek(H + 2 * (first and hl - extra or j * N - 1 - extra))
        local heights = f:read(hlen)
        seek(Mo + (first and ml or j * N - 2))
        local materials = f:read(mlen)
        assert(heights and #heights == hlen and materials and #materials == mlen, 'ter short read')
        if not first then
          local at = 1 + 2 * extra
          east.hq[j - 1] = heights:byte(at) + 256 * heights:byte(at + 1)
          if hq.inner then east.hq.inner[j - 1] = heights:byte(1) + 256 * heights:byte(2) end
          east.mat[j - 1] = materials:byte(1)
        end
        if not last then
          local at = hlen
          hq[j] = heights:byte(at - 1) + 256 * heights:byte(at)
          if hq.inner then hq.inner[j] = heights:byte(at - 3) + 256 * heights:byte(at - 2) end
          mat[j] = materials:byte(mlen)
        end
      end
    else
      for j = j0, j1 - 1 do
        if hq.inner then
          seek(H + 2 * (j * N + hl - 1))
          local more = f:read(2)
          assert(more and #more == 2, 'ter short read')
          hq.inner[j] = more:byte(1) + 256 * more:byte(2)
        end
        seek(H + 2 * (j * N + hl))
        local s = f:read(2)
        assert(s and #s == 2, 'ter short read')
        hq[j] = s:byte(1) + 256 * s:byte(2)
        seek(Mo + j * N + ml)
        s = f:read(1)
        assert(s and #s == 1, 'ter short read')
        mat[j] = s:byte(1)
      end
    end
    if names then
      local tail = size - (Mo + N * N)
      seek(Mo + N * N)
      local s = f:read(min(tail, M.TER_LIST_MAX))
      assert(s and #s >= 4, 'ter listing short read')
      -- (a declared count past 255 is no listing this format can have: rejected as declared, never cut down to 255)
      local cnt, at = u32le(s, 1), 5
      if cnt > 255 then error('ter listing declares ' .. cnt .. ' materials (at most 255)', 0) end
      for k = 1, cnt do
        local len = s:byte(at)
        assert(len and at + len <= #s, 'ter listing does not fit')
        names[k] = s:sub(at + 1, at + len)
        at = at + 1 + len
      end
      for k = #names, cnt + 1, -1 do names[k] = nil end
    end
    return hq, mat
  end)
  f:close()
  if not ok then error(a, 0) end
  return a, b
end

------------------------------------------------------------------------------------------
-- state: install generations, ownership, pool
--
-- A generation's sides are registered hidden and shown together once all four have succeeded (an all-hole side is an
-- intentional empty side, not a failure). Any side failing (template, .ter, patch, pool, cap, write, register, an
-- error) abandons the whole generation: its objects and the retired ones are deleted and no rim stands for this
-- install (v3: skip the rim for this install; the retired generation belongs to the block that was replaced). The
-- write window only defers a side: nothing is shown meanwhile.
-- Ownership: a path is held (holders) from the moment it is written (a pending entry until the next unit registers
-- its object), an object recorded (cur.sides / retired) as soon as it is registered, and both stay recorded until its
-- delete or move succeeded; a path is written only when nothing holds it.

local ctx = {}
local R -- { gen, cur, retired, holders, tpl, buf, shown, material, warned, onDisk, leftover, writeLog, counters }

M.DELETE_TRIES = 3            -- a retired object whose delete failed this often waits for the next clear / install

local function newState(gen)
  return { gen = gen or 0, cur = nil, retired = {}, holders = {}, tpl = {}, buf = {}, shown = false, warned = {},
    onDisk = {},          -- pool path -> bytes this module wrote there (the footprint the hard bound counts)
    leftover = {},        -- lowered path -> bytes of a rim_* file in the pool folder that could not be deleted
    writeLog = {},        -- { t (ms), bytes } of the writes in the rolling window, oldest first
    written = 0, writes = 0, reused = 0, refused = 0, deferredFrames = 0, deferring = false, swept = 0,
    abandoned = 0, failedWrites = 0, deleteFails = 0 }
end
R = newState()

-- ms, wall time (os.clockhp in game; os.clock is process CPU time on Linux, wall time on Windows)
local function now()
  if ctx.now then return ctx.now() end
  if os.clockhp then return os.clockhp() * 1000 end
  return os.clock() * 1000
end
local function warn(key, msg)
  if R.warned[key] then return end
  R.warned[key] = true
  local l = ctx.log or rawget(_G, 'log')
  if l then l('W', 'beamngEarth', 'rimskirt: ' .. tostring(msg)) end
end

-- ctx (all optional, PART 2 supplies what core has):
--   isRenderEnabled() -> bool   terrain.isRenderEnabled
--   inViewFrame() -> bool       core.inViewFrame
--   onPending(bool)             mirrors M._rimPending (core's beginFrame demand)
--   log(level, tag, msg)        default the game's log
--   now() -> ms                 wall clock (governor charges, the write window); default os.clockhp
--   open(path, mode)            default io.open (tests)
--   readFile(path) -> bytes     template and sidecar bytes (default io.open 'rb' / readFile)
--   decodeJson(text) -> table   the sidecar decoded (default the game's jsonDecode)
--   templateDir, poolDir        default M.TEMPLATE_DIR / M.POOL_DIR
-- (M.active: core's flag, true while the setting is on; terrain.setRenderEnabled forwards only then.)
function M.init(c)
  ctx = c or {}
end

local function setPending(v)
  v = v and true or false
  if v == M._rimPending then return end
  M._rimPending = v
  if ctx.onPending then pcall(ctx.onPending, v) end
end

-- every side of cur succeeded (built, reused or empty)
local function fullyBuilt(cur) return cur ~= nil and cur.done == true end

-- a retired object whose delete is still worth a unit (not failed DELETE_TRIES times)
local function retiredDue()
  for _, e in ipairs(R.retired) do
    if (e.fails or 0) < M.DELETE_TRIES then return true end
  end
  return false
end

local function recompute()
  local cur = R.cur
  setPending((cur ~= nil and (#cur.queue > 0 or cur.refresh ~= nil))
    or (fullyBuilt(cur) and R.shown and retiredDue()))
end

-- engine-facing helpers (only reached once a rim exists, i.e. with the flag on)
local function objById(id) return id and scenetree.findObjectById(id) end
local function setHidden(o, h) if o.setHidden then o:setHidden(h) else o.hidden = h end end

-- An entry (cur.sides / retired) is one of: empty (an all-hole side: no path, no object); pending (its file written,
-- no object yet: write and register are separate units); owned (id: a registered object; or obj: an object whose
-- registration failed half-way, id unknown, kept until its delete succeeds). R.holders[path] = the entry holding it.
local function release(e)
  if e.path and R.holders[e.path] == e then R.holders[e.path] = nil end
end
local function owns(e) return e ~= nil and (e.id ~= nil or e.obj ~= nil or e.pending == true) end

-- Delete e's object: true when it is gone (deleted now, or already; a pending entry has none), its path released;
-- false (the delete raised): nothing released, e.fails counted (the caller keeps e).
local function deleteObj(e)
  if not e then return true end
  local o = (e.id and objById(e.id)) or e.obj
  if o then
    local ok, err = pcall(o.delete, o)
    if not ok then
      e.fails = (e.fails or 0) + 1
      R.deleteFails = R.deleteFails + 1
      warn('delete', 'delete failed: ' .. tostring(err))
      return false
    end
  end
  e.obj, e.pending = nil, nil
  release(e)
  return true
end

-- Every entry of list deleted; returns those whose delete failed (still owned: their paths stay held).
local function deleteAll(list)
  local keep = {}
  for _, e in ipairs(list) do
    if not deleteObj(e) then keep[#keep + 1] = e end
  end
  return keep
end

local function ensureMaterial()
  if R.material then return end
  local m = scenetree.findObject(M.MATERIAL)
  if not m then
    m = createObject('Material')
    m:setField('mapTo', 0, M.MATERIAL)
    m:setField('version', 0, '1.5')
    m:setField('baseColorFactor', 0, M.COLOR)
    m:setField('vertColor', 0, '1')      -- (stage 0: the shape's vertex colours multiply the base colour)
    m:setField('roughnessFactor', 0, '1')
    m:setField('metallicFactor', 0, '0')
    m.canSave = false
    m:registerObject(M.MATERIAL)
    R.materialOwned = true
  end
  R.material = m:getID()
end

local function poolDir() return ctx.poolDir or M.POOL_DIR end

-- A file's size (the pool's accounting of a file it could not delete); unknown: MAX_POOL_BYTES (the bound assumes
-- the worst, so no write passes it).
local function fileSize(p)
  local okO, f = pcall(ctx.open or io.open, p, 'rb')
  if okO and f then
    local n = f:seek('end')
    f:close()
    if n then return n end
  end
  if FS and FS.stat then
    local ok, s = pcall(FS.stat, FS, p)
    if ok and type(s) == 'table' and tonumber(s.filesize) then return tonumber(s.filesize) end
  end
  return M.MAX_POOL_BYTES
end

-- p (a pool file or its .tmp) deleted: true when it is not on disk afterwards
local function removeGone(p)
  if not FS:fileExists(p) then return true, false end
  pcall(FS.removeFile, FS, p)
  return not FS:fileExists(p), true
end

-- p could not be deleted: it counts in the footprint (bytes, or its size on disk)
local function noteLeftover(p, bytes)
  R.leftover[p:lower()] = bytes or fileSize(p)
  warn('leftover', 'could not delete ' .. p .. ': counted in the pool bound')
end

-- tmp + rename (cloudctl._replace): the engine never sees a short file; on failure the target is left alone and
-- the caller does not register anything. Never raises (open, write, close and rename each in pcall): a failure
-- deletes the .tmp (or counts it as a leftover). Returns (ok, bytes written to disk: the .tmp's, whether or not the
-- rename went through, for the write window; 0 when the .tmp was never opened).
function M._replace(path, data)
  local tmp = path .. '.tmp'
  local okO, f = pcall(ctx.open or io.open, tmp, 'wb')
  if not okO or not f then
    if not okO then         -- (raised: the .tmp may exist, empty)
      local okG, gone = pcall(removeGone, tmp)
      if not (okG and gone) then pcall(noteLeftover, tmp, nil) end
    end
    return false, 0
  end
  -- data: a string, or a list of strings written in order (patchParts: never concatenated)
  local wrote = 0
  if type(data) == 'table' then
    for i = 1, #data do wrote = wrote + #data[i] end
  else
    wrote = #data
  end
  local okW, w = pcall(function()
    if type(data) == 'table' then return f:write(unpack(data)) end
    return f:write(data)
  end)
  local okC, closed = pcall(f.close, f)
  -- (a failed write may have written part of it: counted whole)
  if okW and w and okC and closed then
    local okR, moved = pcall(FS.renameFile, FS, tmp, path)
    if okR and (moved == 0 or moved == true) then return true, wrote end
  end
  local okG, gone = pcall(removeGone, tmp)
  if not (okG and gone) then pcall(noteLeftover, tmp, wrote) end
  return false, wrote
end

-- Two pooled paths per side; a path is written only when no object holds it (delete-before-reuse: a stale holder is
-- deleted first, so the engine loads the new file, farfield.lua freeSlot). The name carries the template format
-- (rim_f2_*): a format-1 file left on disk (no colours, the old material) is never a pool path, so it is never loaded
-- as one (its 'rim_' prefix keeps it in sweepPool's reach).
function M.poolPath(side, which)
  return (ctx.poolDir or M.POOL_DIR) .. 'rim_f' .. M.FORMAT .. '_' .. side .. '_' .. which .. '.cdae'
end
local function freePath(side)
  for _, w in ipairs({ 'a', 'b' }) do
    local p = M.poolPath(side, w)
    if not R.holders[p] then return p end
  end
  -- both held (not expected: an install deletes every older retired object): free the retired one if it deletes
  for i, e in ipairs(R.retired) do
    if e.side == side and deleteObj(e) then
      table.remove(R.retired, i)
      return e.path
    end
  end
  return nil
end

-- Every rim_* file in the pool folder that no object holds deleted (crash leftovers, a stray .tmp, a pool file from an
-- earlier run): core calls it when the setting turns on, clear(true) at the level's end / setting off. Never creates
-- the folder. Each deletion is checked: a file still there is counted in the footprint (R.leftover), so the hard bound
-- holds against it. When the folder cannot be listed, the pool's own 10 names (and format 1's) and their .tmp are
-- checked instead. Returns the files deleted.
function M.sweepPool()
  if not (FS and FS.fileExists) then return 0 end
  local dir = poolDir()
  local ok, found = false, nil
  if FS.findFiles then ok, found = pcall(FS.findFiles, FS, dir, 'rim_*', 0, false, false) end
  if not ok or type(found) ~= 'table' then
    warn('sweepList', 'pool folder not listed: its own names checked')
    found = {}
    for _, side in ipairs(PARTS) do
      for _, w in ipairs({ 'a', 'b' }) do
        -- (and format 1's names: rim_<side>_<a|b>.cdae)
        for _, p in ipairs({ M.poolPath(side, w), dir .. 'rim_' .. side .. '_' .. w .. '.cdae' }) do
          found[#found + 1] = p
          found[#found + 1] = p .. '.tmp'
        end
      end
    end
  end
  local held, ldir = {}, dir:lower()
  for p in pairs(R.holders) do held[p:lower()] = true end
  if R.atlas then held[R.atlas.path:lower()] = true end
  local n = 0
  for _, p in ipairs(found) do
    local lp = type(p) == 'string' and p:lower()
    -- (the game may hand back another case: compared lowered; only names directly in the pool folder)
    if lp and lp:sub(1, #ldir) == ldir and not lp:sub(#ldir + 1):find('/', 1, true) and not lp:find('..', 1, true)
        and lp:sub(#ldir + 1, #ldir + 4) == 'rim_' and not held[lp] then
      local gone, existed = removeGone(p)
      local bytes
      for q, b in pairs(R.onDisk) do
        if q:lower() == lp then bytes = b; R.onDisk[q] = nil end
      end
      if gone then
        R.leftover[lp] = nil
        if existed then n = n + 1 end
      else
        noteLeftover(p, R.leftover[lp] or bytes)
      end
    end
  end
  R.swept = R.swept + n
  return n
end

-- Bytes written in the last WRITE_WINDOW_MS (older entries dropped in place: no table per call).
local function windowBytes()
  local t, wl, sum = now(), R.writeLog, 0
  while wl[1] and t - wl[1].t >= M.WRITE_WINDOW_MS do table.remove(wl, 1) end
  for i = 1, #wl do sum = sum + wl[i].n end
  return sum
end

local function footprint()
  local s = 0
  for _, n in pairs(R.onDisk) do s = s + n end
  for _, n in pairs(R.leftover) do s = s + n end
  return s
end

-- As for far-tile retextures, use a fresh name (the engine caches by path).
-- Only the active map and its replacement can coexist. Both count against the
-- same footprint and rolling write limits as the shapes.
local function removeAtlas(path)
  local n = R.onDisk[path]
  R.onDisk[path] = nil
  if not removeGone(path) then noteLeftover(path, n) end
end

local function setMap(m, path)
  m:setField('baseColorMap', 0, path or '')
  m:setField('vertColor', 0, path and '0' or '1')
  assert(m:flush() ~= false, 'rim material flush failed')
  assert(m:reload() ~= false, 'rim material reload failed')
end

local function switchAtlas(cur, edges)
  if edges and cur.rgb then
    for side, rgb in pairs(cur.rgb) do edges[side] = M.matchEdge(edges[side], rgb) end
  end
  local old = R.atlas
  if not edges and not old then return true end
  local m = objById(R.material)
  if not m then return false end
  local path
  if edges then
    if old and edges.S == old.edges.S and edges.N == old.edges.N and edges.W == old.edges.W
        and edges.E == old.edges.E then return true end
    local dds = M.edgeDDS(edges)
    if footprint() + #dds > M.MAX_POOL_BYTES or windowBytes() + #dds > M.WRITE_CAP_BYTES then return false end
    R.serial = (R.serial or 0) + 1
    path = poolDir() .. 'rim_' .. cur.session .. '_' .. R.serial .. '.color.dds'
    local ok, wrote = M._replace(path, dds)
    if wrote > 0 then
      R.writeLog[#R.writeLog + 1] = { t = now(), n = wrote }
      R.written = R.written + wrote
    end
    if not ok then removeAtlas(path); return false end
    R.onDisk[path] = #dds
  end
  if not pcall(setMap, m, path) then
    pcall(setMap, m, old and old.path)
    if path then removeAtlas(path) end
    return false
  end
  R.atlas = path and { path = path, edges = edges } or nil
  if old then removeAtlas(old.path) end
  return true
end

local function readBytes(path)
  if ctx.readFile then return ctx.readFile(path) end
  local f = io.open(path, 'rb')
  if f then
    local d = f:read('*all')
    f:close()
    return d
  end
  return readFile and readFile(path)
end

-- Work split into governed units (tq566 s5, real game, N = 1024: one whole side was a p95 18.7 ms unit against the
-- 4 ms budget). A side is a coroutine (buildSide) that yields between units, naming the next one; step resumes it
-- once per unit. Per-unit sizes (each split evenly, ceil(n / size) parts):
M.READ_ROWS = 512             -- rows of a W/E column read (one seek pair a row: ~4.3 us a row in game)
M.PLAN_SLOTS = 512            -- slots planned (~3.2 us a slot in game before putQuad lost its table)
M.BOUNDS_VERTS = 12288        -- stored vertices of one bounds pass (lo / hi, then the mesh radius)
M.CHECK_VERTS = 4096          -- template vertices checked (verts, then norms blob; once per N and session)

local yield = coroutine.yield
local function parts(n, size) return math.ceil(n / size) end
local function range(n, k, i) return floor(n * i / k), floor(n * (i + 1) / k) end

-- The prepared template for N, loaded inside a side's coroutine (validated in pcall before any buffer exists), one
-- governed unit each: the .cdae read ('tpl'), the sidecar read ('tplJson'), its decode ('tplDecode'), the header,
-- vmap and offsets ('tplHead'), then the three blobs' contents in CHECK_VERTS units ('tplCheck'; in game the read +
-- decode in one unit measured p95 6.4 / max 12.6 ms, 2026-12-17). nil when rejected (remembered: false).
local function decodeJson(text)
  local dec = ctx.decodeJson or rawget(_G, 'jsonDecode')
  assert(dec, 'no JSON decoder')
  return dec(text)
end
local function loadTemplate(N)
  local base = (ctx.templateDir or M.TEMPLATE_DIR) .. 'rim_' .. N
  local v, bytes, text, sc
  local ok, err = pcall(function()
    bytes = readBytes(base .. '.cdae')
    assert(type(bytes) == 'string', 'template not read')
  end)
  if ok then
    yield('tplJson')
    ok, err = pcall(function()
      text = readBytes(base .. '.json')
      assert(type(text) == 'string', 'sidecar not read')
    end)
  end
  if ok then
    yield('tplDecode')
    ok, err = pcall(function() sc = decodeJson(text) end)
    text = nil
  end
  if ok then
    yield('tplHead')
    ok, err = pcall(function() v = M._tplBegin(bytes, sc, N) end)
  end
  local t
  for _, check in ipairs({ M._tplVerts, M._tplColors, M._tplNorms }) do
    if not ok then break end
    local k = parts(v.nv, M.CHECK_VERTS)
    for i = 0, k - 1 do
      yield('tplCheck')
      ok, err = pcall(check, v, range(v.nv, k, i))
      if not ok then break end
    end
  end
  if ok then ok, t = pcall(M._tplFinish, v); err = t end
  if not ok then
    warn('tpl' .. N, 'template rim_' .. N .. ' rejected: ' .. tostring(err))
    R.tpl[N] = false
    return nil
  end
  R.tpl[N] = t
  return t
end

-- (tests, rimcheck) governed units of one side that is planned and written (not reused, not empty), template loaded;
-- and of loading the template of N (once per N and session, before the first side's read)
function M.sideUnits(N, side)
  local reads = side == 'W' and parts(N, M.READ_ROWS) or 1
  return reads + parts(N, M.PLAN_SLOTS) + 2 * parts(4 * M.quadCount(N), M.BOUNDS_VERTS) + 2   -- (+ write, register)
end
-- (.cdae read, sidecar read, decode, header + the blob checks: verts, colors, norms)
function M.templateUnits(N) return 4 + 3 * parts(4 * M.quadCount(N), M.CHECK_VERTS) end

local function buffers(t)
  local b = R.buf[t.N]
  if not b then
    b = { pos = ffi.new('float[?]', 3 * t.nv), nrm = ffi.new('float[?]', 3 * t.nv), col = ffi.new('uint32_t[?]', t.nv) }
    R.buf[t.N] = b
  end
  return b
end

local function finite(v) return type(v) == 'number' and v == v and v > -INF and v < INF end

-- A block installed (loadBlock's commit, or a successful rewet / rollback): a new rim generation that supersedes the
-- current one (its queued and partial sides are abandoned). info = { terPath, N, sq, x0, y0, zBase, maxH, session,
-- aid }; terPath must lie in info.session's own folder. Returns the generation, or nil (info rejected: the rim
-- cleared).
function M.onInstall(info)
  local ok = type(info) == 'table' and type(info.session) == 'string' and M.validTerPath(info.terPath, info.session)
    and M.SIZES[info.N] and finite(info.sq) and info.sq > 0 and finite(info.x0) and finite(info.y0)
    and finite(info.zBase) and finite(info.maxH) and info.maxH > 0
  -- A photo-only refresh passes the current block itself. Keep its complete rim
  -- visible until the replacement is ready, even if writes are being throttled.
  local previous = info == R.cur and fullyBuilt(R.cur) and R.cur or nil
  -- Retire the current objects. Hide immediately if their geometry may be stale.
  R.retired = deleteAll(R.retired)
  local old = R.cur
  if old then
    for _, side in ipairs(PARTS) do
      local e = old.sides[side]
      if e and e.id then
        local o = objById(e.id)
        if o then
          if not previous then setHidden(o, true) end
          R.retired[#R.retired + 1] = e
        else release(e) end
      elseif owns(e) then           -- (pending: released; a half-registered object: deleted or kept retired)
        if not deleteObj(e) then R.retired[#R.retired + 1] = e end
      end
    end
  end
  R.gen = R.gen + 1
  if not ok then
    R.cur = nil
    R.retired = deleteAll(R.retired)
    warn('info', 'install info rejected')
    recompute()
    return nil
  end
  R.cur = {
    gen = R.gen, session = info.session, aid = info.aid, terPath = info.terPath, N = info.N, sq = info.sq,
    base = info.base, previous = previous, profile = info.profile,
    -- Only an in-place refresh of this exact install can reuse its lines.
    -- A move, regrade or rewet always gets the new .ter, even at the same centre.
    photoLines = previous and previous.photoLines or nil,
    x0 = info.x0, y0 = info.y0, zBase = info.zBase, maxH = info.maxH,
    sides = {}, queue = { 'S', 'N', 'W', 'E' }, done = false,
  }
  -- Only the server-owned companion of this exact terrain revision.
  local stem = info.terPath:gsub('_wet%.ter$', '.ter')
  if info.banks == stem:gsub('%.ter$', '_banks.cdae') then
    R.cur.banks = info.banks
    R.cur.queue[#R.cur.queue + 1] = 'banks'
  end
  -- (r3 b) shown from the terrain's state now: setRenderEnabled returns early when unchanged, so no later callback
  local re = ctx.isRenderEnabled and ctx.isRenderEnabled()
  local vf = ctx.inViewFrame and ctx.inViewFrame()
  R.shown = (re and not vf) and true or false
  recompute()
  return R.gen
end
M.onRewet = M.onInstall

function M.onProfile(sides)
  local cur = R.cur
  if not cur then return end
  local old = cur.profile or {}
  if sides.N == old.N and sides.E == old.E and sides.S == old.S and sides.W == old.W then
    cur.nextProfile = nil
    return
  end
  if cur.done then
    cur.profile, cur.base = sides, cur.refresh or cur.base
    if cur.edges then M.onInstall(cur) end
  elseif cur.edges == nil then cur.profile = sides
  else cur.nextProfile = sides end
end

-- A block may get its first photo late, or replace a stand-in. Never mix revisions
-- across sides. Until the first read we can just change the job's input.
function M.onPhoto(base)
  local cur = R.cur
  if not cur then return end
  -- Textured sides already have the right UVs. Coalesce quick/final revisions
  -- and change just the shared texture in a governed unit, keeping the mesh live.
  if cur.done and cur.edges and R.atlas then
    cur.refresh = base ~= cur.base and base or nil
    recompute()
    return
  end
  -- A final photo can arrive midway through building the quick photo's sides.
  -- The UVs are identical. Pick it up in the texture unit instead of restarting.
  -- Preserve the previous complete rim even for a palette fallback in progress.
  if not cur.done and cur.edges ~= nil and (cur.edges or cur.previous) then
    cur.nextBase = base ~= cur.base and base or nil
    return
  end
  if base == cur.base then return end
  cur.base = base
  if cur.edges ~= nil then M.onInstall(cur) end
end

-- Every object and the state gone (the material too with withMaterial: mission end / flag off). The pool files stay
-- (overwritten atomically by the next rim) unless withMaterial. An object whose delete fails stays retired (owned).
function M.clear(withMaterial)
  local list = {}
  if R.cur then
    for _, side in ipairs(PARTS) do
      local e = R.cur.sides[side]
      if owns(e) then list[#list + 1] = e end
    end
  end
  for _, e in ipairs(R.retired) do list[#list + 1] = e end
  R.cur = nil
  R.retired = deleteAll(list)
  if withMaterial then
    if R.material and R.materialOwned then
      local m = objById(R.material)
      if m then m:delete() end
    end
    R.material, R.materialOwned = nil, nil
    if R.atlas then removeAtlas(R.atlas.path); R.atlas = nil end
    M.sweepPool()       -- (every unheld rim_* file: the pool's own, a .tmp, a crash's; each deletion checked)
    R.tpl, R.buf, R.poolDir = {}, {}, nil
  end
  recompute()
end

-- Any loadBlock failure: the rim goes (core sets its holed state nil).
function M.onLoadFail() M.clear(false) end

-- An anchor switch: gen = the generation installed by this switch's own load (nil: none, e.g. a view rebase or a
-- failed import) clears everything; the current generation keeps its rim under the new anchor id.
function M.onAnchor(gen, aid)
  local cur = R.cur
  if gen == nil or cur == nil or gen ~= cur.gen then
    if cur or #R.retired > 0 then M.clear(false) end
    return
  end
  cur.aid = aid or cur.aid
end

-- cur's objects shown or hidden together (only a complete generation is ever shown). All or nothing: every non-empty
-- side's object must exist (else nothing is touched); a setHidden that raises while showing hides the ones already
-- shown (while hiding, the rest are still hidden). Returns true, or (false, why): the caller abandons the generation.
local function showSides(cur, on)
  local objs = {}
  for _, side in ipairs(PARTS) do
    local e = cur.sides[side]
    if e and not e.empty then
      local o = e.id and objById(e.id)
      if not o then return false, 'side ' .. side .. ' has no object' end
      objs[#objs + 1] = o
    end
  end
  local bad
  for i, o in ipairs(objs) do
    local ok, err = pcall(setHidden, o, not on)
    if not ok then
      bad = tostring(err)
      if on then
        for k = 1, i do pcall(setHidden, objs[k], true) end
        break
      end
    end
  end
  if bad then return false, bad end
  return true
end

-- A complete generation shown / hidden; a failure (see showSides) abandons it: no partial rim stays.
local abandon
local function publish(cur, on)
  local ok, why = showSides(cur, on)
  if not ok then abandon(cur, 'show', 'show: ' .. tostring(why)) end
  return ok
end

-- terrain.setRenderEnabled's real changes (on: the terrain drawn), and core's view frame entered / left. Never shown
-- in a view frame (r3 b, as onInstall); a generation still building stays hidden.
function M.setShown(on)
  local vf = ctx.inViewFrame and ctx.inViewFrame()
  R.shown = (on and not vf) and true or false
  local cur = R.cur
  if fullyBuilt(cur) then publish(cur, R.shown)
  elseif cur and cur.previous then
    local ok, why = showSides(cur.previous, R.shown)
    if not ok then abandon(cur, 'show', why) end
  end
  recompute()
end

-- Everything a side's file content depends on besides the template of N (fixed) and the module's constants: the
-- format, N, the square size, the height scale, the side's height and material lines and the colour each material id
-- resolves to in this .ter's own listing (palKey: M.palette's key; the same material bytes in another .ter can mean
-- other materials). Equal keys = byte-identical files (the block's position is the object's, not the file's). Exact
-- (no hash): ~7 kB at N = 2048 plus up to 7 KiB for the photo edge and its slope.
function M.sideKey(N, sq, maxH, hq, mat, palKey, edge)
  -- Write the same little-endian key in a single buffer instead of allocating
  -- and joining up to 2048 small strings per side.
  local stride = edge and hq.inner and 5 or 3
  local bytes = ffi.new('uint8_t[?]', stride * N)
  for i = 0, N - 1 do
    local at, h = i * stride, hq[i]
    bytes[at], bytes[at + 1], bytes[at + 2] = h % 256, floor(h / 256), mat[i]
    if stride == 5 then
      local inner = hq.inner[i]
      bytes[at + 3], bytes[at + 4] = inner % 256, floor(inner / 256)
    end
  end
  return string.format('f%d|%d|%.17g|%.17g|', M.FORMAT, N, sq, maxH)
    .. (palKey or '-') .. '|' .. ffi.string(bytes, stride * N) .. (edge or '')
end

-- The retired generation's object of side with content key, still alive, taken back for cur (no file written): moved
-- to cur's position, hidden until cur is complete. It leaves R.retired only once the move went through. nil when
-- there is none.
local function reuse(cur, side, key)
  for i, e in ipairs(R.retired) do
    if e.id and e.side == side and e.key == key and not e.fails then
      local o = objById(e.id)
      if not o then return nil end
      local ok = pcall(function()
        if not cur.previous then
          o:setPosition(vec3(cur.x0, cur.y0, cur.zBase))
          setHidden(o, true)
        end
      end)
      if not ok then return nil end       -- (still retired, still owned: the side is written anew)
      table.remove(R.retired, i)
      e.gen = cur.gen
      cur.sides[side] = e
      R.reused = R.reused + 1
      return e
    end
  end
  return nil
end

-- Build one side of the current generation, registered hidden: runs as a coroutine (step: one resume per governed
-- unit, charged there), yielding the next unit's name between units ('tpl', 'tplJson', 'tplDecode', 'tplHead',
-- 'tplCheck', 'read', 'plan', 'bounds', 'radius', 'write', 'register'; 'deferred': the write window is full, the write
-- waits). Units (N = 1024, template loaded): S / N / E 7, W 8:
--   read (a row line whole; a column in READ_ROWS parts), then the content key and the equal-content reuse;
--   plan in PLAN_SLOTS parts (an all-hole side ends here: empty); lo / hi in BOUNDS_VERTS parts;
--   the mesh radius in BOUNDS_VERTS parts, the last one also cutting the file's parts (patchParts);
--   write: the window, the pool path, the hard bound, tmp + rename; the path is held from here on (a pending entry);
--   register: the TSStatic created and registered (in game the write + register unit was max 27 ms, 2026-12-17).
-- W also reads E. Only retain these narrow lines for this install's photo rim,
-- so a later measured profile doesn't repeat thousands of terrain-file seeks.
-- Returns (true, 'built' | 'reused' | 'empty') or (false, why): a failure, the generation is abandoned (step).
function M.buildSide(cur, side)
  local N = cur.N
  local t = R.tpl[N]
  if t == nil then
    t = loadTemplate(N)
    if t then yield('read') end
  end
  if not t then return false, 'template' end
  if cur.edges == nil then
    local ok, edges = pcall(M.readPhoto, cur.base, cur.terPath, cur.session, ctx.open)
    cur.edges = ok and edges or false
  end
  local edge = cur.edges and cur.edges[side] or nil
  local data = edge and cur.profile and cur.profile[side]
  local outer, rgb = M.profile(data, N, cur.sq, cur.zBase)
  if rgb then
    cur.rgb = cur.rgb or {}
    cur.rgb[side] = rgb
  end
  local axis = M.lines(side, N)
  local hq, mat, names = {}, {}, {}
  if edge then hq.inner = {} end
  local k = axis == 'row' and 1 or parts(N, M.READ_ROWS)
  local cached = edge and cur.photoLines and cur.photoLines[side]
  if cached then
    hq, mat, k = cached.hq, cached.mat, 0
  elseif side == 'W' then
    cur.east = { hq = {}, mat = {}, names = names }
  elseif side == 'E' and cur.east then
    hq, mat, names = cur.east.hq, cur.east.mat, cur.east.names
    cur.east, k = nil, 0
  end
  for i = 0, k - 1 do
    if i > 0 then yield('read') end
    local j0, j1 = range(N, k, i)
    local ok, err = pcall(M.readTerLines, cur.terPath, N, side, ctx.open, j0, j1, hq, mat,
                          not edge and i == 0 and names or nil, cur.east)
    if not ok then
      warn('ter' .. cur.gen .. side, 'terrain lines ' .. side .. ': ' .. tostring(err))
      return false, 'ter'
    end
  end
  if edge and not cached then
    cur.photoLines = cur.photoLines or {}
    cur.photoLines[side] = { hq = hq, mat = mat }
  end
  local pal = not edge and M.palette(names)
  local key = M.sideKey(N, cur.sq, cur.maxH, hq, mat, pal and pal.key, edge)
  local aligned = edge and cur.profile ~= nil
  if aligned then key = key .. '|' end
  if outer then key = key .. tostring(cur.zBase) .. data:sub(1, #data - 6144) end
  if reuse(cur, side, key) then return true, 'reused' end
  local b = buffers(t)
  local p = { side = side, N = N, sq = cur.sq, maxH = cur.maxH, col = b.col, edge = edge, outer = outer, aligned = aligned }
  local real = 0
  k = parts(N, M.PLAN_SLOTS)
  for i = 0, k - 1 do
    yield('plan')
    if pal and i == 0 then p.cs = M.sideColour(side, N, mat, pal) end   -- (the side's mean: charged in the first plan unit)
    local s0, s1 = range(N, k, i)
    real = real + M.planSide(p, hq, mat, b.pos, b.nrm, t.vmap, s0, s1)
  end
  if real == 0 then         -- (every slot a hole: nothing to draw, intentionally)
    cur.sides[side] = { side = side, gen = cur.gen, key = key, empty = true }
    return true, 'empty'
  end
  local nv = t.nv
  local lo, hi = { INF, INF, INF }, { -INF, -INF, -INF }
  k = parts(nv, M.BOUNDS_VERTS)
  for i = 0, k - 1 do
    yield('bounds')
    local k0, k1 = range(nv, k, i)
    M._lohi(b.pos, k0, k1, lo, hi)
  end
  local c, sr = M._centre(lo, hi)
  local mr2 = 0
  for i = 0, k - 1 do
    yield('radius')
    local k0, k1 = range(nv, k, i)
    mr2 = M._radius2(b.pos, k0, k1, c, mr2)
  end
  local uv = edge and M.edgeUV(t, side) or nil
  local okP, data = pcall(M.patchParts, t, b.pos, b.nrm, lo, hi, c, sr, radiusOf(mr2), b.col, uv)
  if not okP then
    warn('patch', 'patch: ' .. tostring(data))
    return false, 'patch'
  end
  return M.writePart(cur, side, key, data, #t.bytes)
end

-- Use the same bounded pair of paths as the four regular parts. Avoid
-- retaining a new engine mesh resource for every moving-block revision.
function M.writePart(cur, side, key, data, n)
  yield('write')
  -- (step checks the window before resuming a write: this only catches a clock that moved in between)
  while windowBytes() + n > M.WRITE_CAP_BYTES do
    if side == 'banks' then return false, 'budget' end
    yield('deferred')
  end
  local path = freePath(side)
  if not path then return false, 'pool' end
  -- the hard bound: the pool after this write, with its .tmp beside the old file while it is written (a leftover the
  -- sweep could not delete counts: swept once more before refusing)
  local function over()
    return footprint() - (R.onDisk[path] or 0) - (R.leftover[path:lower()] or 0) + 2 * n > M.MAX_POOL_BYTES
  end
  if over() and next(R.leftover) and not cur.swept then
    cur.swept = true
    M.sweepPool()
  end
  if over() then
    R.refused = R.refused + 1
    warn('cap', 'pool over ' .. M.MAX_POOL_BYTES .. ' bytes: not written')
    return false, 'cap'
  end
  if not R.poolDir then
    R.poolDir = true
    if FS.directoryCreate then FS:directoryCreate(poolDir()) end
  end
  local okW, wrote = M._replace(path, data)     -- (never raises)
  data = nil
  if wrote > 0 then         -- (on disk whether or not it was published: the window counts it)
    R.writeLog[#R.writeLog + 1] = { t = now(), n = wrote }
    R.written = R.written + wrote
  end
  if not okW then           -- (the target left as it was: onDisk still right)
    -- (a rename that raised after moving the file: what is at path now is counted)
    if not R.onDisk[path] and FS:fileExists(path) then R.onDisk[path] = n end
    R.failedWrites = R.failedWrites + 1
    warn('write' .. side, 'write failed: ' .. path)
    return false, 'write'
  end
  R.onDisk[path], R.leftover[path:lower()] = n, nil
  R.writes = R.writes + 1
  -- held from the moment it is written: a pending entry (no object yet) until the next unit registers it. Abandoned
  -- in between (a new install, clear, a failure), the pending entry only releases the path: the file stays counted in
  -- onDisk, unheld (overwritten by a later write or swept); no object ever loaded it.
  local e = { path = path, side = side, gen = cur.gen, key = key, pending = true }
  cur.sides[side] = e
  R.holders[path] = e
  yield('register')
  ensureMaterial()
  local o = createObject('TSStatic')
  local okR, id = pcall(function()
    o:setField('shapeName', 0, path)
    o:setField('collisionType', 0, 'None')
    o:setField('decalType', 0, 'None')
    o:setField('dynamic', 0, 'true')
    o:setField('castShadows', 0, '0') -- the vertical curtain is only a gap filler
    o.canSave = false
    o.hidden = true
    o:setPosition(vec3(cur.x0, cur.y0, cur.zBase))
    if o:registerObject('bngEarthRim_' .. cur.gen .. '_' .. side) == false then error('registerObject returned false') end
    local i = o:getID()
    if i == nil then error('no object id') end
    return i
  end)
  if not okR then
    -- (registered or not, id known or not: the object is deleted through its reference; a delete that fails keeps it
    -- owned, its path held, for the abandonment's delete and the retired list)
    warn('register', 'register failed: ' .. tostring(id))
    e.pending, e.obj = nil, o
    if deleteObj(e) then cur.sides[side] = nil end
    return false, 'register'
  end
  -- owned from here on: recorded before anything else can raise (the generation's abandonment deletes it)
  e.pending, e.id = nil, id
  local okA, errA = pcall(function() scenetree.MissionGroup:addObject(o) end)
  if not okA then
    warn('add', 'addObject failed: ' .. tostring(errA))
    return false, 'add'
  end
  return true, 'built'
end

local function installBanks(cur)
  if reuse(cur, 'banks', cur.banks) then return true end
  local data = readBytes(cur.banks)
  if type(data) ~= 'string' or #data == 0 or #data > 320 * 1024 then return false end
  return M.writePart(cur, 'banks', cur.banks, data, #data)
end

-- Governor charging (the governor passed in; nil: run unpaced, tests). One unit of kind: false when the governor
-- refuses; else true and fn's pcall results, its time charged either way.
function M.runUnit(gov, kind, fn, ...)
  if gov and not gov:try(kind) then return false end
  local t0 = now()
  local res = { pcall(fn, ...) }
  if gov then gov:charge(kind, now() - t0) end
  return true, unpack(res)
end

-- One unit of a side's coroutine: (true, res, why) when the side finished, false when it yielded (job.next: the next
-- unit). An error inside it raises here (runUnit's pcall: the generation is abandoned).
local function resumeJob(job)
  R.lastUnit = job.next
  job.units = job.units + 1
  local ok, a, b = coroutine.resume(job.co)
  if not ok then error(a, 0) end
  if coroutine.status(job.co) == 'dead' then return true, a, b end
  job.next = a
  return false
end

-- A side of cur failed: the whole generation goes (its objects and the retired ones deleted, failures kept retired),
-- no rim for this install.
function abandon(cur, side, why)  -- (the local declared above publish)
  warn('abandon' .. tostring(why), 'generation ' .. cur.gen .. ' abandoned at side ' .. side .. ': ' .. tostring(why))
  R.abandoned = R.abandoned + 1
  local list = {}
  for _, s in ipairs(PARTS) do
    local e = cur.sides[s]
    if owns(e) then list[#list + 1] = e end
  end
  for _, e in ipairs(R.retired) do list[#list + 1] = e end
  if R.cur == cur then R.cur = nil end
  R.retired = deleteAll(list)
  recompute()
end

-- At most one unit a frame: the next side of the current generation, else (once it is complete and shown) the retired
-- objects' deletes. Returns true when a unit ran.
function M.step(gov)
  if not M._rimPending then return false end
  local cur = R.cur
  if cur and #cur.queue > 0 then
    local job = cur.job
    -- a write due and the write window full: wait without a unit (no governor try); the side keeps its work so far
    if job and job.side ~= 'banks' and (job.next == 'write' or job.next == 'deferred') then
      local t = R.tpl[cur.N]
      if windowBytes() + (t and #t.bytes or 0) > M.WRITE_CAP_BYTES then
        R.deferring, R.deferredFrames = true, R.deferredFrames + 1
        return false
      end
    end
    R.deferring = false
    if not job then
      local side = cur.queue[1]
      job = { side = side, next = R.tpl[cur.N] == nil and 'tpl' or 'read', units = 0 }
      job.co = coroutine.create(function()
        local ok, why
        if side == 'banks' then
          local ran, installed = pcall(installBanks, cur)
          if not ran or not installed then
            -- Keep the four gap fillers even if the optional shape failed.
            local e = cur.sides[side]
            if owns(e) and not deleteObj(e) then R.retired[#R.retired + 1] = e end
            cur.sides[side] = nil
          end
          ok = true
        else
          ok, why = M.buildSide(cur, side)
        end
        if ok and #cur.queue == 1 and (cur.edges or R.atlas) and R.material then
          yield('texture')
          if cur.edges and cur.nextBase then
            local read, newer = pcall(M.readPhoto, cur.nextBase, cur.terPath, cur.session, ctx.open)
            if read and newer then cur.base, cur.edges, cur.nextBase = cur.nextBase, newer, nil end
          end
          -- All sides ready. A failed texture write falls back to their vertex
          -- colours. Never show a new block with the previous block's texture.
          if not switchAtlas(cur, cur.edges) and not switchAtlas(cur, nil) then return false, 'texture' end
        end
        return ok, why
      end)
      cur.job = job
    end
    local side = job.side
    local ran, ok, fin, res, why = M.runUnit(gov, M.KIND, resumeJob, job)
    if not ran then return false end
    if ok and not fin then
      if job.next == 'deferred' then R.deferring, R.deferredFrames = true, R.deferredFrames + 1 end
      return true
    end
    cur.job = nil
    if not ok or not res then
      abandon(cur, side, ok and why or ('error: ' .. tostring(fin)))
      return true
    end
    table.remove(cur.queue, 1)
    if #cur.queue == 0 then       -- all four succeeded: shown together (or, failing that, abandoned: publish)
      if cur.previous then
        local hidden, err = showSides(cur.previous, false)
        if not hidden then abandon(cur, 'refresh', err); return true end
        cur.previous = nil
      end
      cur.done = true
      if R.shown and not publish(cur, true) then return true end
      if cur.nextBase then M.onPhoto(cur.nextBase) end
      if cur.nextProfile then M.onProfile(cur.nextProfile) end
    end
    recompute()
    return true
  end
  if fullyBuilt(cur) and cur.refresh then
    local base = cur.refresh
    local ran, ok, edges = M.runUnit(gov, M.KIND, function()
      local lines = M.readPhoto(base, cur.terPath, cur.session, ctx.open)
      if lines and switchAtlas(cur, lines) then return lines end
    end)
    if not ran then return false end
    cur.refresh, cur.base = nil, base
    if ok and edges then cur.edges = edges; recompute()
    else M.onInstall(cur) end  -- missing marker or failed upload: rebuild with the normal fallback
    return true
  end
  if fullyBuilt(cur) and R.shown and retiredDue() then
    local ran, ok, keep = M.runUnit(gov, M.DELETE_KIND, deleteAll, R.retired)
    if not ran then return false end
    if ok then R.retired = keep
    else          -- (raised part-way: every entry kept; an object already gone is released at the next try)
      for _, e in ipairs(R.retired) do e.fails = (e.fails or 0) + 1 end
    end
  end
  recompute()
  return false
end

-- (tests / debug) a copy of the state's shape
function M.state()
  local cur = R.cur
  local s = { gen = R.gen, shown = R.shown, pending = M._rimPending, retired = #R.retired, holders = 0,
    footprint = footprint(), written = R.written, writes = R.writes, reused = R.reused, refused = R.refused,
    deferring = R.deferring, deferredFrames = R.deferredFrames, swept = R.swept, abandoned = R.abandoned,
    failedWrites = R.failedWrites, deleteFails = R.deleteFails, leftover = 0, lastUnit = R.lastUnit }
  local wb = 0
  for i = 1, #R.writeLog do wb = wb + R.writeLog[i].n end
  s.windowBytes = wb      -- (as last pruned)
  for _ in pairs(R.holders) do s.holders = s.holders + 1 end
  for _, n in pairs(R.leftover) do s.leftover = s.leftover + n end
  if cur then
    s.cur = { gen = cur.gen, session = cur.session, aid = cur.aid, queued = #cur.queue, done = cur.done, sides = {},
      building = cur.job and cur.job.side, nextUnit = cur.job and cur.job.next, units = cur.job and cur.job.units }
    for k, e in pairs(cur.sides) do s.cur.sides[k] = e.id or false end
  end
  return s
end

-- (tests) a fresh state, the generation counter kept
function M._reset() R = newState(R.gen); M._rimPending = false end

return M
