-- Terrain rim skirt (tq566): fills the terrain block's outer ring of holes (the .ter writer forces material 255 on rows
-- and columns 0 and N-1, native terrainblock.rs) with four draw-only TSStatics, one per side, so the far field never
-- shows through the gap at the block's edge.
--
-- Each side is a copy of a prebuilt template (tools/make_rim_template.py: rim_<N>.cdae + rim_<N>.json) with its
-- vertices, normals and bounds written in place: no mesh is built here. Per slot along a side: the ring square
-- (horizontal, its inner heights carried flat to the block's outer edge, inset INSET m), a curtain down to
-- zBase - DROP on the outer edge, and on S/N slots 0 and N-1 a return curtain facing W/E. A slot whose neighbouring
-- real square is a hole (material 255), and W/E slots 0 and N-1 (the corners belong to S/N), collapse to one point.
--
-- Collision: none ever. collisionType None (a None TSStatic never collides: probe 2026-12-17), and nothing here calls
-- be:reloadCollision or touches Forest.
-- Flag off: core never requires this module (PART 2 wiring), so nothing here runs, allocates or touches files. The
-- module allocates nothing at load: ffi buffers, templates and the material come with the first piece.
-- Disk: 8 pooled files in POOL_DIR (MAX_POOL_BYTES, WRITE_CAP_BYTES below); clear(true) (level end, setting off) and
-- sweepPool (setting on) delete them, so nothing stays between runs but a crash's, swept at the next turn-on.
--
-- Core wires it through init(ctx) and the event functions (onInstall / onAnchor / onLoadFail / setShown / step /
-- clear); see M.init for the ctx fields.
local ffi = require('ffi')
local M = {}

M.KIND = 'rim'                -- governor unit kind of one side's piece (governor.lua PRIOR rim)
M.DELETE_KIND = 'delete'      -- the retired objects' deletes
M.MATERIAL = 'bngEarthRim'
M.VERSION_WORD = 0x007C001F   -- cdae.VERSION_WORD
M.FORMAT = 1                  -- sidecar format (make_rim_template.FORMAT)
M.INSET = 0.01                -- m: the outer edge inside the block's edge
M.DROP = 8                    -- m: the curtain's bottom below zBase
M.HOLE = 255
M.SIDES = { 'S', 'N', 'W', 'E' }
M.SIZES = { [512] = true, [1024] = true, [2048] = true }
M.TEMPLATE_DIR = '/levels/beamng_earth/art/shapes/beamngEarth/rim/'
M.POOL_DIR = '/temp/beamngEarth/rim/'
M.COLOR = '0.36 0.32 0.25 1'  -- flat earth
M.TER_PATH = '^/temp/beamngEarth/[^/]+/[^/]+%.ter$'
M._rimPending = false         -- cached: work waits (core's beginFrame demand; ctx.onPending mirrors it)
-- Disk caps (tq566 owner requirement: no ~150 MB of placeholder churn per drive). The pool is 8 fixed paths (4 sides x
-- a/b, overwritten in place), so its footprint is at most 8 files + one .tmp: 9 x 885,801 B at N = 2048 (~8 MB).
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
-- plan (pure): one side's corners, in the block's local frame (x - x0, y - y0, z - zBase)

-- Writes template quad q's corners a, b, c, d (CCW from its front) and its face normal into pos / nrm (0-based float
-- arrays, 3 per stored vertex; vmap: 1-based Lua list, template vertex k -> stored index, nil = identity).
local function putQuad(pos, nrm, vmap, q, ax, ay, az, bx, by, bz, cx, cy, cz, dx, dy, dz)
  local ux, uy, uz = bx - ax, by - ay, bz - az
  local vx, vy, vz = dx - ax, dy - ay, dz - az
  local nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
  local l = sqrt(nx * nx + ny * ny + nz * nz)
  if l > 0 then nx, ny, nz = nx / l, ny / l, nz / l else nx, ny, nz = 0, 0, 1 end
  local k = 4 * q
  local P = { ax, ay, az, bx, by, bz, cx, cy, cz, dx, dy, dz }
  for c = 0, 3 do
    local s = vmap and vmap[k + c + 1] or (k + c)
    pos[3 * s], pos[3 * s + 1], pos[3 * s + 2] = P[3 * c + 1], P[3 * c + 2], P[3 * c + 3]
    nrm[3 * s], nrm[3 * s + 1], nrm[3 * s + 2] = nx, ny, nz
  end
end

local function collapseQuad(pos, nrm, vmap, q, x, y, z)
  putQuad(pos, nrm, vmap, q, x, y, z, x, y, z, x, y, z, x, y, z)
end

-- One side's geometry. p = { side, N, sq, maxH }; hq / mat: 0-based arrays along the side's height / material line
-- (.ter u16 samples, material bytes); heights z = hq * maxH / 65536 above zBase, in doubles (float32 on store).
-- Returns (real slots drawn, slots collapsed).
function M.planSide(p, hq, mat, pos, nrm, vmap)
  local side, N, sq, scale = p.side, p.N, p.sq, p.maxH / 65536
  local ins, zb, far = M.INSET, -M.DROP, N * sq - M.INSET
  local real, collapsed = 0, 0
  local ns = side == 'S' or side == 'N'
  for s = 0, N - 1 do
    local ia, ib, im, isReal = M.slotSource(side, s, N)
    local ha, hb = hq[ia] * scale, hq[ib] * scale
    local hole = not isReal or M.isHole(mat[im])
    local qh, qc = M.quadIndex(s, 0, N), M.quadIndex(s, 1, N)
    local qr = (s == 0 or s == N - 1) and M.quadIndex(s, 2, N) or nil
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
        putQuad(pos, nrm, vmap, qh, xa, yo, ha, xb, yo, hb, xb, yi, hb, xa, yi, ha)
        putQuad(pos, nrm, vmap, qc, xa, yo, zb, xb, yo, zb, xb, yo, hb, xa, yo, ha)
        if s == 0 then        -- faces W
          putQuad(pos, nrm, vmap, qr, xa, yi, zb, xa, yo, zb, xa, yo, ha, xa, yi, ha)
        end
        if s == N - 1 then    -- faces E (slot 0 == N-1 never: N >= 512)
          putQuad(pos, nrm, vmap, qr, xb, yo, zb, xb, yi, zb, xb, yi, hb, xb, yo, hb)
        end
      else -- N
        real = real + 1
        putQuad(pos, nrm, vmap, qh, xa, yi, ha, xb, yi, hb, xb, yo, hb, xa, yo, ha)
        putQuad(pos, nrm, vmap, qc, xb, yo, zb, xa, yo, zb, xa, yo, ha, xb, yo, hb)
        if s == 0 then
          putQuad(pos, nrm, vmap, qr, xa, yo, zb, xa, yi, zb, xa, yi, ha, xa, yo, ha)
        end
        if s == N - 1 then
          putQuad(pos, nrm, vmap, qr, xb, yi, zb, xb, yo, zb, xb, yo, hb, xb, yi, hb)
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
        putQuad(pos, nrm, vmap, qh, xo, ya, ha, xi, ya, ha, xi, yb, hb, xo, yb, hb)
        putQuad(pos, nrm, vmap, qc, xo, yb, zb, xo, ya, zb, xo, ya, ha, xo, yb, hb)
      else -- E
        real = real + 1
        putQuad(pos, nrm, vmap, qh, xi, ya, ha, xo, ya, ha, xo, yb, hb, xi, yb, hb)
        putQuad(pos, nrm, vmap, qc, xo, ya, zb, xo, yb, zb, xo, yb, hb, xo, ya, ha)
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

local function isInt(v, lo, hi) return type(v) == 'number' and v == floor(v) and v >= lo and v <= hi end

local SCALARS = { 'shapeRadius', 'tubeRadius', 'meshRadius' }
local TRIPLES = { shapeCenter = 3, meshCenter = 3, shapeBounds = 6, meshBounds = 6 }

-- Check a template (bytes) and its sidecar (decoded JSON) for block size N; error()s on anything wrong (call it in
-- pcall). Returns the prepared template { bytes, nv, patches (sorted by offset), vmap }.
function M.validateTemplate(bytes, sc, N)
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
  local blob = 12 * nv
  for _, f in ipairs({ 'verts', 'norms' }) do
    local at = o[f]
    assert(isInt(at, 8, L - blob), f .. ' blob out of range')
    -- its msgpack bin header (bin16 / bin32) states exactly this length
    if blob <= 0xFFFF then
      local hi, lo = bytes:byte(at - 1, at)
      assert(bytes:byte(at - 2) == 0xC5 and hi * 256 + lo == blob, f .. ' bin header')
    else
      local a, b, c, d = bytes:byte(at - 3, at)
      assert(bytes:byte(at - 4) == 0xC6 and ((a * 256 + b) * 256 + c) * 256 + d == blob, f .. ' bin header')
    end
    patches[#patches + 1] = { at = at, len = blob, field = f }
  end
  table.sort(patches, function(a, b) return a.at < b.at end)
  for i = 2, #patches do
    assert(patches[i].at >= patches[i - 1].at + patches[i - 1].len, 'patched fields overlap')
  end
  return { bytes = bytes, N = N, nv = nv, patches = patches, vmap = (not ident) and vmap or nil }
end

-- Bounds of nv stored vertices (float32 values): lo, hi, centre (3 each), shape radius, mesh radius (both a hair
-- outward, so float32 rounding never culls the outermost vertex).
function M.bounds(pos, nv)
  local lo, hi = { INF, INF, INF }, { -INF, -INF, -INF }
  for k = 0, nv - 1 do
    for a = 1, 3 do
      local v = pos[3 * k + a - 1]
      if v < lo[a] then lo[a] = v end
      if v > hi[a] then hi[a] = v end
    end
  end
  local c, hr = {}, 0
  for a = 1, 3 do
    c[a] = f32(f32(lo[a] + hi[a]) * 0.5)
    local h = f32(f32(hi[a] - lo[a]) * 0.5)
    hr = hr + h * h
  end
  local mr = 0
  for k = 0, nv - 1 do
    local dx, dy, dz = pos[3 * k] - c[1], pos[3 * k + 1] - c[2], pos[3 * k + 2] - c[3]
    local d = dx * dx + dy * dy + dz * dz
    if d > mr then mr = d end
  end
  return lo, hi, c, sqrt(hr) * 1.000001 + 1e-4, sqrt(mr) * 1.000001 + 1e-4
end

-- The template's bytes with pos / nrm (stored order, nv * 3 floats each, ffi float arrays) and the bounds written in.
function M.patchTemplate(t, pos, nrm)
  local nv, b = t.nv, t.bytes
  local lo, hi, c, sr, mr = M.bounds(pos, nv)
  local val = {
    shapeRadius = sr, tubeRadius = sr, meshRadius = mr,
    shapeCenter = c, meshCenter = c,
    shapeBounds = { lo[1], lo[2], lo[3], hi[1], hi[2], hi[3] },
  }
  val.meshBounds = val.shapeBounds
  local parts, cur = {}, 1
  for _, p in ipairs(t.patches) do
    if p.len == 5 then
      parts[#parts + 1] = b:sub(cur, p.at + 1)            -- through the 0xca tag (0-based at)
      local v = val[p.field]
      parts[#parts + 1] = be32(p.k > 0 and v[p.k] or v)
      cur = p.at + 6
    else
      parts[#parts + 1] = b:sub(cur, p.at)
      parts[#parts + 1] = ffi.string(p.field == 'verts' and pos or nrm, p.len)
      cur = p.at + p.len + 1
    end
  end
  parts[#parts + 1] = b:sub(cur)
  local out = table.concat(parts)
  assert(#out == #b, 'patched length')
  return out
end

------------------------------------------------------------------------------------------
-- .ter lines (validated before anything is read past the header)

function M.validTerPath(path)
  return type(path) == 'string' and path:find(M.TER_PATH) ~= nil and not path:find('..', 1, true)
end

-- (hq, mat): 0-based Lua arrays of side's height line (u16) and material line (bytes) from a v9 .ter of size N.
-- error()s on a bad path, header, size or short read (call it in pcall); the file is always closed.
function M.readTerLines(path, N, side, open)
  assert(M.validTerPath(path), 'ter path')
  assert(M.SIZES[N], 'N')
  local f = assert((open or io.open)(path, 'rb'), 'ter open')
  local ok, a, b = pcall(function()
    local head = f:read(5)
    assert(head and #head == 5 and head:byte(1) == 9 and u32le(head, 2) == N, 'ter header')
    local size = f:seek('end')
    local H, Mo = 5, 5 + 2 * N * N
    assert(size and size >= Mo + N * N + 4, 'ter size')
    local axis, hl, ml = M.lines(side, N)
    local hq, mat = {}, {}
    if axis == 'row' then
      f:seek('set', H + 2 * hl * N)
      local s = f:read(2 * N)
      assert(s and #s == 2 * N, 'ter short read')
      for i = 0, N - 1 do
        local lo, hi = s:byte(2 * i + 1, 2 * i + 2)
        hq[i] = lo + 256 * hi
      end
      f:seek('set', Mo + ml * N)
      s = f:read(N)
      assert(s and #s == N, 'ter short read')
      for i = 0, N - 1 do mat[i] = s:byte(i + 1) end
    else
      for j = 0, N - 1 do
        f:seek('set', H + 2 * (j * N + hl))
        local s = f:read(2)
        assert(s and #s == 2, 'ter short read')
        hq[j] = s:byte(1) + 256 * s:byte(2)
        f:seek('set', Mo + j * N + ml)
        s = f:read(1)
        assert(s and #s == 1, 'ter short read')
        mat[j] = s:byte(1)
      end
    end
    return hq, mat
  end)
  f:close()
  if not ok then error(a, 0) end
  return a, b
end

------------------------------------------------------------------------------------------
-- state: install generations, ownership, pool

local ctx = {}
local R -- { gen, cur, retired, holders, tpl, buf, shown, material, warned, onDisk, writeLog, counters }

local function newState(gen)
  return { gen = gen or 0, cur = nil, retired = {}, holders = {}, tpl = {}, buf = {}, shown = false, warned = {},
    onDisk = {},          -- pool path -> bytes this module wrote there (the footprint the hard bound counts)
    writeLog = {},        -- { t (ms), bytes } of the writes in the rolling window, oldest first
    written = 0, writes = 0, reused = 0, refused = 0, deferredFrames = 0, deferring = false, swept = 0 }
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
--   readFile(path) -> bytes     template bytes (default io.open 'rb' / readFile)
--   readJson(path) -> table     sidecar (default jsonReadFile)
--   templateDir, poolDir        default M.TEMPLATE_DIR / M.POOL_DIR
function M.init(c)
  ctx = c or {}
end

local function setPending(v)
  v = v and true or false
  if v == M._rimPending then return end
  M._rimPending = v
  if ctx.onPending then pcall(ctx.onPending, v) end
end

local function fullyBuilt(cur) return cur ~= nil and #cur.queue == 0 end

local function recompute()
  local cur = R.cur
  setPending((cur ~= nil and #cur.queue > 0)
    or (#R.retired > 0 and fullyBuilt(cur) and R.shown))
end

-- engine-facing helpers (only reached once a rim exists, i.e. with the flag on)
local function objById(id) return id and scenetree.findObjectById(id) end
local function setHidden(o, h) if o.setHidden then o:setHidden(h) else o.hidden = h end end

local function deleteObj(e)
  if not e then return end
  local o = objById(e.id)
  if o then o:delete() end
  if e.path and R.holders[e.path] == e.id then R.holders[e.path] = nil end
end

local function ensureMaterial()
  if R.material then return end
  local m = scenetree.findObject(M.MATERIAL)
  if not m then
    m = createObject('Material')
    m:setField('mapTo', 0, M.MATERIAL)
    m:setField('version', 0, '1.5')
    m:setField('baseColorFactor', 0, M.COLOR)
    m:setField('roughnessFactor', 0, '1')
    m:setField('metallicFactor', 0, '0')
    m.canSave = false
    m:registerObject(M.MATERIAL)
    R.materialOwned = true
  end
  R.material = m:getID()
end

-- tmp + rename (cloudctl._replace): the engine never sees a short file; on failure the target is left alone and
-- the caller does not register anything.
function M._replace(path, data)
  local open = ctx.open or io.open
  local tmp = path .. '.tmp'
  local f = open(tmp, 'wb')
  if not f then return false end
  local ok = f:write(data)
  local closed = f:close()
  if ok and closed then
    local moved = FS:renameFile(tmp, path)
    if moved == 0 or moved == true then return true end
  end
  if FS:fileExists(tmp) then FS:removeFile(tmp) end
  return false
end

-- Two pooled paths per side; a path is written only when no object holds it (delete-before-reuse: a stale holder is
-- deleted first, so the engine loads the new file, farfield.lua freeSlot).
function M.poolPath(side, which) return (ctx.poolDir or M.POOL_DIR) .. 'rim_' .. side .. '_' .. which .. '.cdae' end
local function freePath(side)
  for _, w in ipairs({ 'a', 'b' }) do
    local p = M.poolPath(side, w)
    if not R.holders[p] then return p end
  end
  -- both held (not expected: an install deletes every older retired object): free the retired one
  for i, e in ipairs(R.retired) do
    if e.side == side then
      deleteObj(e)
      table.remove(R.retired, i)
      return e.path
    end
  end
  return nil
end

local function poolDir() return ctx.poolDir or M.POOL_DIR end

-- Every rim_* file in the pool folder that no object holds deleted (crash leftovers, a stray .tmp, a pool file from an
-- earlier run): core calls it when the setting turns on, clear(true) at the level's end / setting off. Never creates
-- the folder. Returns the files deleted.
function M.sweepPool()
  if not (FS and FS.findFiles) then return 0 end
  local dir = poolDir()
  local ok, found = pcall(FS.findFiles, FS, dir, 'rim_*', 0, false, false)
  if not ok or type(found) ~= 'table' then return 0 end
  local held, ldir = {}, dir:lower()
  for p in pairs(R.holders) do held[p:lower()] = true end
  local n = 0
  for _, p in ipairs(found) do
    local lp = type(p) == 'string' and p:lower()
    -- (the game may hand back another case: compared lowered; only names directly in the pool folder)
    if lp and lp:sub(1, #ldir) == ldir and not lp:sub(#ldir + 1):find('/', 1, true) and not lp:find('..', 1, true)
        and lp:sub(#ldir + 1, #ldir + 4) == 'rim_' and not held[lp] then
      if FS:fileExists(p) then FS:removeFile(p); n = n + 1 end
      for q in pairs(R.onDisk) do if q:lower() == lp then R.onDisk[q] = nil end end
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
  return s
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

-- The prepared template for N (validated in pcall before any buffer exists), or nil.
local function template(N)
  local t = R.tpl[N]
  if t ~= nil then return t or nil end
  local dir = ctx.templateDir or M.TEMPLATE_DIR
  local ok, res = pcall(function()
    local bytes = readBytes(dir .. 'rim_' .. N .. '.cdae')
    local sc = (ctx.readJson or jsonReadFile)(dir .. 'rim_' .. N .. '.json')
    return M.validateTemplate(bytes, sc, N)
  end)
  if not ok then
    warn('tpl' .. N, 'template rim_' .. N .. ' rejected: ' .. tostring(res))
    R.tpl[N] = false
    return nil
  end
  R.tpl[N] = res
  return res
end

local function buffers(t)
  local b = R.buf[t.N]
  if not b then
    b = { pos = ffi.new('float[?]', 3 * t.nv), nrm = ffi.new('float[?]', 3 * t.nv) }
    R.buf[t.N] = b
  end
  return b
end

local function finite(v) return type(v) == 'number' and v == v and v > -INF and v < INF end

-- A block installed (loadBlock's commit, or a successful rewet / rollback): a new rim generation that supersedes the
-- current one (its queued and partial sides are abandoned). info = { terPath, N, sq, x0, y0, zBase, maxH, session,
-- aid }. Returns the generation, or nil (info rejected: the rim cleared).
function M.onInstall(info)
  local ok = type(info) == 'table' and M.validTerPath(info.terPath) and M.SIZES[info.N]
    and finite(info.sq) and info.sq > 0 and finite(info.x0) and finite(info.y0) and finite(info.zBase)
    and finite(info.maxH) and info.maxH > 0
  -- every object of older generations goes now; the current one's are hidden and retired until this one is shown
  for _, e in ipairs(R.retired) do deleteObj(e) end
  R.retired = {}
  local old = R.cur
  if old then
    for _, side in ipairs(M.SIDES) do
      local e = old.sides[side]
      if e and e.id then
        local o = objById(e.id)
        if o then setHidden(o, true); R.retired[#R.retired + 1] = e
        elseif R.holders[e.path] == e.id then R.holders[e.path] = nil end
      end
    end
  end
  R.gen = R.gen + 1
  if not ok then
    R.cur = nil
    for _, e in ipairs(R.retired) do deleteObj(e) end
    R.retired = {}
    warn('info', 'install info rejected')
    recompute()
    return nil
  end
  R.cur = {
    gen = R.gen, session = info.session, aid = info.aid, terPath = info.terPath, N = info.N, sq = info.sq,
    x0 = info.x0, y0 = info.y0, zBase = info.zBase, maxH = info.maxH,
    sides = {}, queue = { 'S', 'N', 'W', 'E' },
  }
  -- (r3 b) shown from the terrain's state now: setRenderEnabled returns early when unchanged, so no later callback
  local re = ctx.isRenderEnabled and ctx.isRenderEnabled()
  local vf = ctx.inViewFrame and ctx.inViewFrame()
  R.shown = (re and not vf) and true or false
  recompute()
  return R.gen
end
M.onRewet = M.onInstall

-- Every object and the state gone (the material too with withMaterial: mission end / flag off). The pool files stay
-- (overwritten atomically by the next rim) unless withMaterial.
function M.clear(withMaterial)
  if R.cur then
    for _, side in ipairs(M.SIDES) do deleteObj(R.cur.sides[side]) end
  end
  for _, e in ipairs(R.retired) do deleteObj(e) end
  R.cur, R.retired = nil, {}
  if withMaterial then
    if R.material and R.materialOwned then
      local m = objById(R.material)
      if m then m:delete() end
    end
    R.material, R.materialOwned = nil, nil
    if FS and FS.fileExists then
      for _, side in ipairs(M.SIDES) do
        for _, w in ipairs({ 'a', 'b' }) do
          local p = M.poolPath(side, w)
          if not R.holders[p] then
            if FS:fileExists(p) then FS:removeFile(p) end
            R.onDisk[p] = nil
          end
        end
      end
      M.sweepPool()       -- (any other rim_* leftover: a .tmp, a crash's)
    end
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

-- terrain.setRenderEnabled's real changes (on: the terrain drawn), and core's view frame entered / left. Never shown
-- in a view frame (r3 b, as onInstall).
function M.setShown(on)
  local vf = ctx.inViewFrame and ctx.inViewFrame()
  R.shown = (on and not vf) and true or false
  local cur = R.cur
  if cur then
    for _, side in ipairs(M.SIDES) do
      local e = cur.sides[side]
      local o = e and objById(e.id)
      if o then setHidden(o, not R.shown) end
    end
  end
  recompute()
end

-- Everything a side's file content depends on besides the template of N (fixed) and the module's constants: N, the
-- square size, the height scale and the side's height and material lines. Equal keys = byte-identical files (the
-- block's position is the object's, not the file's). Exact (no hash): ~6 kB at N = 2048.
function M.sideKey(N, sq, maxH, hq, mat)
  local parts, ch = { string.format('%d|%.17g|%.17g|', N, sq, maxH) }, string.char
  for i = 0, N - 1 do parts[#parts + 1] = ch(hq[i] % 256, floor(hq[i] / 256), mat[i]) end
  return table.concat(parts)
end

-- The retired generation's object of side with content key, still alive, taken back for cur (no file written): moved
-- to cur's position, shown as cur is. nil when there is none.
local function reuse(cur, side, key)
  for i, e in ipairs(R.retired) do
    if e.side == side and e.key == key then
      local o = objById(e.id)
      if not o then return nil end
      table.remove(R.retired, i)
      o:setPosition(vec3(cur.x0, cur.y0, cur.zBase))
      setHidden(o, not R.shown)
      e.gen = cur.gen
      cur.sides[side] = e
      R.reused = R.reused + 1
      return e
    end
  end
  return nil
end

-- Build one side of the current generation (no governor here: step charges it). Failures abandon the side only;
-- (false, 'deferred'): the write window is full, the side stays queued.
function M.buildSide(cur, side)
  local t = template(cur.N)
  if not t then return false, 'template' end
  local ok, hq, mat = pcall(M.readTerLines, cur.terPath, cur.N, side, ctx.open)
  if not ok then
    warn('ter' .. cur.gen .. side, 'terrain lines ' .. side .. ': ' .. tostring(hq))
    return false, 'ter'
  end
  local key = M.sideKey(cur.N, cur.sq, cur.maxH, hq, mat)
  if reuse(cur, side, key) then return true, 'reused' end
  local b = buffers(t)
  local real = M.planSide({ side = side, N = cur.N, sq = cur.sq, maxH = cur.maxH }, hq, mat, b.pos, b.nrm, t.vmap)
  if real == 0 then return true, 'empty' end
  local n = #t.bytes      -- (the patched file's exact length)
  if windowBytes() + n > M.WRITE_CAP_BYTES then return false, 'deferred' end
  local okP, data = pcall(M.patchTemplate, t, b.pos, b.nrm)
  if not okP then
    warn('patch', 'patch: ' .. tostring(data))
    return false, 'patch'
  end
  local path = freePath(side)
  if not path then return false, 'pool' end
  -- the hard bound: the pool after this write, with its .tmp beside the old file while it is written
  if footprint() - (R.onDisk[path] or 0) + 2 * n > M.MAX_POOL_BYTES then
    R.refused = R.refused + 1
    warn('cap', 'pool over ' .. M.MAX_POOL_BYTES .. ' bytes: not written')
    return false, 'cap'
  end
  if not R.poolDir then
    R.poolDir = true
    if FS.directoryCreate then FS:directoryCreate(poolDir()) end
  end
  if not M._replace(path, data) then      -- (the target left as it was: onDisk still right)
    warn('write' .. side, 'write failed: ' .. path)
    return false, 'write'
  end
  R.onDisk[path] = n
  R.writeLog[#R.writeLog + 1] = { t = now(), n = n }
  R.written, R.writes = R.written + n, R.writes + 1
  ensureMaterial()
  local o = createObject('TSStatic')
  o:setField('shapeName', 0, path)
  o:setField('collisionType', 0, 'None')
  o:setField('decalType', 0, 'None')
  o:setField('dynamic', 0, 'true')
  o.canSave = false
  o.hidden = true
  o:setPosition(vec3(cur.x0, cur.y0, cur.zBase))
  o:registerObject('bngEarthRim_' .. cur.gen .. '_' .. side)
  scenetree.MissionGroup:addObject(o)
  local id = o:getID()
  cur.sides[side] = { id = id, path = path, side = side, gen = cur.gen, key = key }
  R.holders[path] = id
  if R.shown then setHidden(o, false) end
  return true, 'built'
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

-- At most one unit a frame: the next side of the current generation, else (once it is built and shown) the retired
-- objects' deletes. Returns true when a unit ran.
function M.step(gov)
  if not M._rimPending then return false end
  local cur = R.cur
  if cur and #cur.queue > 0 then
    -- the write window full: wait without a unit (no governor try, no .ter read; a template not loaded yet counts 0,
    -- buildSide checks again before its write)
    local t = R.tpl[cur.N]
    if windowBytes() + (t and #t.bytes or 0) > M.WRITE_CAP_BYTES then
      R.deferring, R.deferredFrames = true, R.deferredFrames + 1
      return false
    end
    R.deferring = false
    local side = cur.queue[1]
    local ran, ok, res, why = M.runUnit(gov, M.KIND, M.buildSide, cur, side)
    if not ran then return false end
    if ok and why == 'deferred' then
      R.deferring, R.deferredFrames = true, R.deferredFrames + 1
      return true
    end
    table.remove(cur.queue, 1)
    if not ok then warn('build', 'side ' .. side .. ': ' .. tostring(res)) end
    recompute()
    return true
  end
  if #R.retired > 0 and fullyBuilt(cur) and R.shown then
    local ran = M.runUnit(gov, M.DELETE_KIND, function()
      for _, e in ipairs(R.retired) do deleteObj(e) end
    end)
    if not ran then return false end
    R.retired = {}
  end
  recompute()
  return false
end

-- (tests / debug) a copy of the state's shape
function M.state()
  local cur = R.cur
  local s = { gen = R.gen, shown = R.shown, pending = M._rimPending, retired = #R.retired, holders = 0,
    footprint = footprint(), written = R.written, writes = R.writes, reused = R.reused, refused = R.refused,
    deferring = R.deferring, deferredFrames = R.deferredFrames, swept = R.swept }
  local wb = 0
  for i = 1, #R.writeLog do wb = wb + R.writeLog[i].n end
  s.windowBytes = wb      -- (as last pruned)
  for _ in pairs(R.holders) do s.holders = s.holders + 1 end
  if cur then
    s.cur = { gen = cur.gen, session = cur.session, aid = cur.aid, queued = #cur.queue, sides = {} }
    for k, e in pairs(cur.sides) do s.cur.sides[k] = e.id or false end
  end
  return s
end

-- (tests) a fresh state, the generation counter kept
function M._reset() R = newState(R.gen); M._rimPending = false end

return M
