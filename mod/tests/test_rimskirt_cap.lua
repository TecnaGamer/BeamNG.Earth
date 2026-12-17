-- nice -n 19 luajit mod/tests/test_rimskirt_cap.lua
-- rimskirt disk caps (tq566 owner requirement: no ~150 MB of placeholder churn per drive, total under ~50 MB):
--  * flag OFF: the module's hooks write nothing and create no folder;
--  * footprint at N = 2048 over 50 installs / anchor switches / render toggles never passes MAX_POOL_BYTES (measured on
--    disk after every step and at every rename, the .tmp beside the old file), and state().footprint matches the disk;
--  * per-block write volume (4 sides of distinct content); an equal side reuses the retired object (no write);
--  * the stray sweep deletes unheld rim_* files in the pool folder only;
--  * the write window: past WRITE_CAP_BYTES in WRITE_WINDOW_MS a side due to write waits (no governor try; its read /
--    plan / bounds units already ran), then builds.
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local C = dofile(dir .. '/rimtest_common.lua')
local S = dofile(dir .. '/stubs.lua')
local J = dofile(dir .. '/minijson.lua')

------------------------------------------------------------------------------------------
-- flag OFF: no write, no folder. Every FS door counted (a metatable), io.open writes counted.
do
  local fsCalls, writes, opens = 0, 0, 0
  local realOpen = io.open
  io.open = function(p, mode)
    opens = opens + 1
    if mode and mode:find('[wa]') then writes = writes + 1 end
    return realOpen(p, mode)
  end
  FS = setmetatable({}, { __index = function() fsCalls = fsCalls + 1; return function() return false end end })
  package.loaded['beamngEarth/rimskirt'] = nil
  local R0 = require('beamngEarth/rimskirt')
  R0.init({ isRenderEnabled = function() return true end, inViewFrame = function() return false end })
  local gov = { try = function() return true end, charge = function() end }
  for _ = 1, 50 do R0.step(gov) end
  R0.setShown(true); R0.setShown(false); R0.onAnchor(nil); R0.onAnchor(3, 4); R0.onLoadFail(); R0.clear(false)
  T.check(fsCalls == 0 and writes == 0 and opens == 0, 'flag off: no FS call (no folder, no write), no file opened ('
    .. fsCalls .. ' FS, ' .. opens .. ' opens)')
  T.check(R0.state().footprint == 0 and R0.state().writes == 0, 'flag off: nothing on disk')
  io.open = realOpen
  package.loaded['beamngEarth/rimskirt'] = nil
end

------------------------------------------------------------------------------------------
C.installFS()
local R = require('beamngEarth/rimskirt')
local POOL = R.POOL_DIR
local N = 2048
local TER = '/temp/beamngEarth/s1/hm_1_0_0_1.ter'
C.writeTer(TER, N, function(i, j) return 3000 + ((i * 7 + j * 13) % 4000) end)
local TPL = #C.readReal(C.TPL_DIR .. 'rim_2048.cdae')
local clock, renderOn = 0, true
R.init({ isRenderEnabled = function() return renderOn end, inViewFrame = function() return false end,
  now = function() return clock end, open = C.vopen, templateDir = C.TPL_DIR, readFile = C.readReal,
  readJson = function(p) return J.decode(C.readReal(p)) end })
local free = { try = function() return true end, charge = function() end }
local function pump(n) for _ = 1, n or 1 do R.step(free) end end
local function live() return #S.liveOf('TSStatic') end
local function info(maxH, x0, aid)
  return { terPath = TER, N = N, sq = 1, x0 = x0 or -1024, y0 = -1024, zBase = -40, maxH = maxH, session = 's1',
    aid = aid or 1 }
end

-- the footprint: 50 rounds of installs (distinct content), anchor switches, a nil switch every 7th, render off
-- every 5th (the retired generation then waits: all 8 pool paths held), the clock past the window each round
local peak, peakFiles, agree = 0, 0, true
C.onRename = function()
  local b = C.dirBytes(POOL)
  if b > peak then peak = b end
  local nf = #C.virtualFiles(POOL)
  if nf > peakFiles then peakFiles = nf end
end
local perBlock
for k = 1, 50 do
  clock = clock + R.WRITE_WINDOW_MS + 1
  renderOn = (k % 5 ~= 0)
  local w0 = R.state().written
  local g = R.onInstall(info(2048 + k, -1024 + k, k))
  local function probe()
    local b = C.dirBytes(POOL)
    if b > peak then peak = b end
    if R.state().footprint ~= b then agree = false end
  end
  C.sides(R, free, 4, probe)
  for _ = 1, 2 do pump(1); probe() end      -- (the retired deletes)
  if k == 1 then perBlock = R.state().written - w0 end
  R.onAnchor(g, k + 100)
  if k % 7 == 0 then R.onAnchor(nil) end
end
C.onRename = nil
T.check(peak <= R.MAX_POOL_BYTES, 'footprint never past MAX_POOL_BYTES (peak ' .. peak .. ' B)')
T.check(peak <= 9 * TPL and peakFiles <= 9, 'at most 8 pool files + 1 .tmp (' .. peakFiles .. ' files)')
T.check(agree, 'state().footprint matches the files on disk')
T.check(perBlock == 4 * TPL, 'one block of distinct content writes 4 x template (' .. tostring(perBlock) .. ' B)')
T.check(R.state().refused == 0, 'the hard bound never had to refuse')
print(string.format('measured: N=2048 template %d B, per block %d B, peak footprint %d B (%d files incl. .tmp), '
  .. '50 rounds wrote %d B', TPL, perBlock, peak, peakFiles, R.state().written))

-- an equal block reinstalled (another anchor position): its sides reuse the retired objects, nothing written
renderOn = true
clock = clock + R.WRITE_WINDOW_MS + 1
R.onInstall(info(5000)); C.sides(R, free, 4); pump(2)
local w0, ids = R.state().written, {}
for _, o in ipairs(S.liveOf('TSStatic')) do ids[o.id] = true end
R.onInstall(info(5000, 512)); C.sides(R, free, 4); pump(2)
local same = true
for _, o in ipairs(S.liveOf('TSStatic')) do if not ids[o.id] or o.pos.x ~= 512 or o.hidden then same = false end end
T.check(R.state().written == w0 and live() == 4 and same and R.state().retired == 0 and not R._rimPending,
  'equal content: retired objects reused at the new position, shown, no write')
T.check(R.state().reused >= 4, 'reuse counted')
R.onInstall(info(5001)); C.sides(R, free, 4); pump(2)
T.check(R.state().written == w0 + 4 * TPL and live() == 4, 'changed content: written again')

-- the stray sweep: unheld rim_* in the pool folder go; held files, other names and other folders stay
local function put(vp, s) local f = assert(io.open(C.realOf(vp), 'wb')); f:write(s or 'x'); f:close() end
put(POOL .. 'rim_S_a.cdae.tmp'); put(POOL .. 'rim_old_v0.cdae'); put(POOL .. 'keep.txt')
put('/temp/beamngEarth/other/rim_S_a.cdae')
local held = {}
for _, o in ipairs(S.liveOf('TSStatic')) do held[o.fields.shapeName] = true end
local n = R.sweepPool()
local left = C.virtualFiles(POOL, 'rim_')
local onlyHeld = #left == 4
for _, p in ipairs(left) do if not held[p] then onlyHeld = false end end
T.check(n >= 2 and onlyHeld, 'sweep: only the 4 held pool files left (' .. n .. ' deleted, ' .. #left .. ' left)')
T.check(FS:fileExists(POOL .. 'keep.txt') and FS:fileExists('/temp/beamngEarth/other/rim_S_a.cdae'),
  'sweep: other names and other folders untouched')
T.check(R.state().footprint == C.dirBytes(POOL) - 1, 'footprint still matches (keep.txt aside)')
R.clear(true)
T.check(#C.virtualFiles(POOL, 'rim_') == 0 and R.state().footprint == 0 and live() == 0, 'clear(true): no rim file left')
-- core's turn-on after a crash: a fresh state, leftovers swept
R._reset()
put(POOL .. 'rim_N_b.cdae', string.rep('y', 1000)); put(POOL .. 'rim_E_a.cdae.tmp')
T.check(R.sweepPool() == 2 and #C.virtualFiles(POOL, 'rim_') == 0, 'turn-on sweep: a crash\'s leftovers deleted')

-- the write window: a fixed clock, distinct blocks until it is full, then the queued side waits (no governor try)
R._reset()
local tries = 0
local gov = { try = function() tries = tries + 1; return true end, charge = function() end }
local cap = math.floor(R.WRITE_CAP_BYTES / TPL)        -- whole files that fit in the window
local k, maxWin = 0, 0
repeat
  k = k + 1
  R.onInstall(info(6000 + k))
  C.sides(R, gov, 4, function() maxWin = math.max(maxWin, R.state().windowBytes) end)
  for _ = 1, 2 do R.step(gov) end
until R.state().deferring or k > 40
local st = R.state()
T.check(st.writes == cap and st.deferring and st.cur.queued == 4 * k - cap,
  'window full after ' .. cap .. ' files: the rest queued (' .. st.writes .. ' writes, ' .. st.cur.queued .. ' queued)')
T.check(maxWin <= R.WRITE_CAP_BYTES, 'window never past WRITE_CAP_BYTES (' .. maxWin .. ' B)')
local t0 = tries
for _ = 1, 200 do R.step(gov) end
T.check(tries == t0 and R.state().writes == cap and R._rimPending, 'deferred: 200 frames, no unit, still pending')
clock = clock + R.WRITE_WINDOW_MS
C.sides(R, gov, 4)
for _ = 1, 6 do R.step(gov) end        -- (the retired generation's delete unit follows the last side)
st = R.state()
T.check(not st.deferring and st.cur.queued == 0 and live() == 4 and not R._rimPending,
  'window passed: the deferred sides built, none dropped')
T.check(st.footprint <= 8 * TPL, 'pool still 8 files at most')

R.clear(true)
C.cleanup()
T.done('test_rimskirt_cap')
