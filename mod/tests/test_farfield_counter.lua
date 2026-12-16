-- luajit mod/tests/test_farfield_counter.lua  (tq387 C9 stage 1: the pending main-tile counter equals a full walk; an idle frame does no walk)
-- Stage 1: pendingMainCount is an O(1) counter of the main (not prefetch) tiles in `pending`, kept at every write of
-- `pending` and of a pending tile's `prefetch`; it equals a full walk after any sequence of messages, frames, anchor
-- switches (with global tiles carried), clears and colour replacements; and a frame where the sweep waits on a carried
-- tile does not walk `pending` (no read of any pending tile's `prefetch`). The design: DESIGN-C9.md section 4, the
-- ruling FABLE-C9-verdict.md sections 4 and 5 (test 8's idle part, test 11).
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local S = dofile(dir .. '/stubs.lua')
local farfield = require('beamngEarth/farfield')
farfield.SPARE_MAX = 0
local geodesy = require('beamngEarth/geodesy')
local geotile = require('beamngEarth/geotile')
local lattice = require('beamngEarth/lattice')

local free = { clock = function() return 0 end }
function free:try() return true end
function free:charge() end
function free:chargeMotion() end
local function step(n) for _ = 1, n or 1 do farfield.update(free, 1 / 60, nil) end end

-- (counter, full walk); on a tree without the counter: two values that never match, so the test fails, not errors
local pendingMain = farfield._pendingMain or function() return -1, -2 end

-- The drive-2 keys (FEEDBACK2: carried at three rebases running): anchors near m10_294_381's centre.
local Z = 10
local KEYS = { { 294, 381 }, { 295, 380 }, { 295, 381 } }
local function gkey(x, y) return 'm' .. Z .. '_' .. x .. '_' .. y end
local cLat, cLon = geotile.centre(Z, 294, 381)
local A = {
  geodesy.newAnchor(cLat, cLon),
  geodesy.newAnchor(cLat + 0.02, cLon + 0.03),
  geodesy.newAnchor(cLat + 0.04, cLon + 0.06),
  geodesy.newAnchor(cLat + 0.06, cLon + 0.09),
}
local PZ = 640
local BLK = { cx = 100000, cy = 0 } -- the terrain block far away: terrain mode covers none of these tiles

-- A far_tile of global key (x, y) under anchor id aid (placed in anchor object a). opts: state, shape, texture.
local function gmsg(a, aid, x, y, opts)
  opts = opts or {}
  local cl, cn = geotile.centre(Z, x, y)
  local q = geotile.quad(a, Z, x, y)
  local k = gkey(x, y)
  return { type = 'far_tile', anchorId = aid, key = k, level = 7, pos = { 0, 0, PZ }, err = 4, frame = { cl, cn },
    shape = opts.shape or ('/temp/beamngEarth/t/c9_' .. k .. '.cdae'), state = opts.state or 'group',
    material = opts.material, texture = opts.texture,
    poly = { q[1][1], q[1][2], q[2][1], q[2][2], q[3][1], q[3][2], q[4][1], q[4][2] } }
end
-- A far_tile of local key l_i_j under anchor id aid.
local function lmsg(aid, l, i, j, opts)
  opts = opts or {}
  local s = lattice.L0 * 2 ^ l
  local k = l .. '_' .. i .. '_' .. j
  return { type = 'far_tile', anchorId = aid, key = k, level = l, pos = { i * s, j * s, opts.z or 100 }, err = 1,
    shape = opts.shape or ('/temp/beamngEarth/t/c9_' .. aid .. '_' .. k .. '.cdae'), state = opts.state or 'group',
    material = opts.material, texture = opts.texture }
end

local bad = {} -- shape paths whose file is missing (spawn fails)
FS.fileExists = function(_, p) return not bad[p] end

------------------------------------------------------------------------------------------
-- 1. the counter equals a full walk after every operation (verdict test 11; DESIGN-C9 section 6)
do
  local seed = 12345
  local function rnd(n) seed = (seed * 1103515245 + 12345) % 2147483648; return math.floor(seed / 65536) % n + 1 end -- (the high bits: the low bits of this LCG cycle with a short period)
  local LOCALS = {}
  for i = 0, 3 do for j = 0, 2 do LOCALS[#LOCALS + 1] = { 0, i, j } end end
  local aid, ai, sess, rev = 1, 1, 'sA', 0
  farfield.setNearVisual('terrain')
  farfield.switchAnchor(aid, false, BLK, sess, A[ai])
  local function anyKey()
    if rnd(2) == 1 then local g = KEYS[rnd(#KEYS)]; return gkey(g[1], g[2]), g end
    local l = LOCALS[rnd(#LOCALS)]
    return l[1] .. '_' .. l[2] .. '_' .. l[3], nil, l
  end
  local function tileMsg(k, g, l, opts)
    if g then return gmsg(A[ai], aid, g[1], g[2], opts) end
    return lmsg(aid, l[1], l[2], l[3], opts)
  end
  local ops, bad1, first = {}, 0, nil
  local function note(name)
    ops[name] = (ops[name] or 0) + 1
    local c, w = pendingMain()
    if c ~= w then
      bad1 = bad1 + 1
      first = first or string.format('%s (op %d): counter %s, walk %s', name, bad1, tostring(c), tostring(w))
    end
  end
  for _ = 1, 600 do
    local op = rnd(12)
    if op <= 3 then -- a tile (group or prefetch), maybe textured; a key re-sent replaces the pending one
      local k, g, l = anyKey()
      rev = rev + 1
      local opts = { state = rnd(3) == 1 and 'prefetch' or 'group' }
      if rnd(2) == 1 then
        opts.material = 'bngEarthFar_c9_' .. k
        opts.texture = '/temp/beamngEarth/t/c9_' .. k .. '_r' .. rev .. '.dds'
      end
      if rnd(8) == 1 then opts.shape = '/temp/beamngEarth/t/c9_bad_' .. rev .. '.cdae'; bad[opts.shape] = true end
      farfield.onTile(tileMsg(k, g, l, opts))
      note('tile')
    elseif op == 4 then -- a swap naming 1-3 keys (a prefetched one becomes a group tile) and removing 0-2
      local add, rem = {}, {}
      for _ = 1, rnd(3) do add[#add + 1] = (anyKey()) end
      for _ = 1, rnd(3) - 1 do rem[#rem + 1] = (anyKey()) end
      farfield.onSwap({ type = 'far_swap', anchorId = aid, id = rnd(100000), add = add, remove = rem })
      note('swap')
    elseif op == 5 then -- a far_remove: of the current anchor (evicts a pending tile) or of the anchor before
      farfield.onRemove({ type = 'far_remove', anchorId = rnd(3) == 1 and aid - 1 or aid, key = (anyKey()) })
      note('remove')
    elseif op == 6 then -- a colour replacement of a pending or shown tile (its shape may fail: ff startGroup drops it)
      local k, g, l = anyKey()
      local cur = farfield._pending(k) or farfield._tile(k)
      if cur and cur.texture then
        rev = rev + 1
        local opts = { material = 'bngEarthFar_c9_' .. k, texture = '/temp/beamngEarth/t/c9_' .. k .. '_r' .. rev .. '.dds',
          shape = '/temp/beamngEarth/t/c9_' .. k .. '_x' .. rev .. '.cdae' }
        if rnd(3) == 1 then bad[opts.shape] = true end
        farfield.onRetex({ anchorId = aid, key = k, texture = opts.texture, replacement = tileMsg(k, g, l, opts) })
        note('retex')
      end
    elseif op <= 9 then
      step(rnd(3))
      note('step')
    elseif op == 10 then -- an anchor switch: a rebase or a teleport, same session mostly (globals carried)
      aid, ai = aid + 1, ai % #A + 1
      if rnd(6) == 1 then sess = (sess == 'sA') and 'sB' or 'sA' end
      farfield.switchAnchor(aid, rnd(2) == 1, BLK, sess, A[ai])
      note('switch')
    elseif op == 11 then
      farfield.onDone({ type = 'far_done', anchorId = aid })
      note('done')
    else
      if rnd(4) == 1 then -- clear, and a new anchor
        farfield.clear()
        note('clear')
        aid = aid + 1
        farfield.switchAnchor(aid, false, BLK, sess, A[ai])
        note('switch')
      else
        step(1)
        note('step')
      end
    end
  end
  T.check(bad1 == 0, 'pending counter equals a full walk after every op (' .. bad1 .. ' mismatches; first: '
    .. tostring(first) .. ')')
  for _, name in ipairs({ 'tile', 'swap', 'remove', 'retex', 'step', 'switch', 'done', 'clear' }) do
    T.check((ops[name] or 0) > 0, 'the fuzz ran a ' .. name)
  end
  farfield.clear()
  local c, w = pendingMain()
  T.check(c == 0 and w == 0, 'cleared: counter 0')
  bad = {}
end

------------------------------------------------------------------------------------------
-- 2. a frame where the sweep waits on a carried tile walks nothing (verdict test 8, its idle part; DESIGN-C9 4)
do
  farfield.setNearVisual('terrain')
  farfield.switchAnchor(21, false, BLK, 'sA', A[1])
  local k = gkey(KEYS[1][1], KEYS[1][2])
  farfield.onTile(gmsg(A[1], 21, KEYS[1][1], KEYS[1][2]))
  farfield.onTile(lmsg(21, 0, 0, 0))
  farfield.onSwap({ type = 'far_swap', anchorId = 21, id = 1, add = { '0_0_0' }, remove = {} })
  step(5)
  local K = farfield._pending(k)
  T.check(K ~= nil and K.loaded and farfield._tile('0_0_0') ~= nil, 'idle: K loaded and waiting, a local tile shown')
  farfield.switchAnchor(22, true, BLK, 'sA', A[2])
  farfield.onDone({ type = 'far_done', anchorId = 22 })
  step(5)
  T.check(farfield._pending(k) == K and farfield.stats().old == 1, 'idle: K carried, no group names it: the sweep waits')
  local c, w = pendingMain()
  T.check(c == 1 and w == 1, 'idle: counter 1 (' .. tostring(c) .. ', walk ' .. tostring(w) .. ')')
  -- a counting proxy on K's prefetch field: pendingMainCount's walk reads it once a frame
  local reads, val = 0, rawget(K, 'prefetch')
  K.prefetch = nil
  setmetatable(K, { __index = function(_, f) if f == 'prefetch' then reads = reads + 1; return val end end })
  step(120)
  setmetatable(K, nil)
  K.prefetch = val
  T.check(reads == 0, 'idle: 120 frames waiting read no pending tile\'s prefetch (' .. reads .. ' reads)')
  T.check(farfield.stats().old == 1, 'idle: still waiting (the carried tile is owed its swap)')
  -- its swap comes under the new anchor: shown, then the sweep
  farfield.onSwap({ type = 'far_swap', anchorId = 22, id = 2, add = { k }, remove = {} })
  step(5)
  T.check(farfield._tile(k) == K and K.shown and farfield.stats().old == 0, 'idle: swapped in, then the sweep')
  c, w = pendingMain()
  T.check(c == 0 and w == 0, 'idle: counter 0 after the swap')
  farfield.clear()
end

T.done('test_farfield_counter')
