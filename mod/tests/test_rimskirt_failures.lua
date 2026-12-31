-- nice -n 19 luajit mod/tests/test_rimskirt_failures.lua
-- rimskirt failure handling (tq566, Codex code review r1 P2s and P3s), each reproducing the reviewer's scenario:
--  P2-1 a failed second .ter open: no side ever visible (not 1 -> 1 -> 2 -> 3), the generation abandoned; an all-hole
--       side is an intentional empty side (the rest shown); the write window never shows a partial rim;
--  P2-2 addObject raising leaves no unrecorded object; a failed retired delete keeps the entry and its path held;
--  P2-3 a refused rename's .tmp bytes count in the write window;
--  P2-4 a .ter of another session (or off the server's names, backslash, control char) is rejected;
--  P2-5 core's load reads the rimSkirt setting settings.lua holds; off stops terrain's forwarding and the governor
--       forgets 'rim';
--  P2-6 a leftover the sweep cannot delete stays counted and the hard bound refuses writes past it;
--  P3   swapped verts / norms sidecar offsets rejected; a failed .ter seek raises.
-- And the split review (r1) P2s: publication all or nothing (a setHidden raising or a missing object abandons, the
-- shown ones hidden again); registration ownership (registerObject false, getID raising, its delete raising); write and
-- register separate units (a pending path released when abandoned in between); a raised open / write / close / rename
-- cleans up its .tmp and counts its bytes in the window.
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local C = dofile(dir .. '/rimtest_common.lua')
local S = dofile(dir .. '/stubs.lua')
local J = dofile(dir .. '/minijson.lua')
C.installFS()

-- the FS stub's renameFile behaves like the engine's: it replaces an existing destination (the game's own
-- jsonWriteFile atomicWrite and rimskirt._replace's .tmp + rename rely on it). os.rename refuses an existing
-- destination on Windows (EEXIST), which left every rewritten pool path unpublished there (CI windows-latest).
do
  local function put(vp, s) local f = assert(io.open(C.realOf(vp), 'wb')); f:write(s); f:close() end
  local a, b, gone = '/temp/rimtest_contract/x.tmp', '/temp/rimtest_contract/x', '/temp/rimtest_contract/none'
  local r0 = C.renames
  put(b, 'old'); put(a, 'new')
  T.check(FS:renameFile(a, b) == 0, 'FS stub: rename over an existing file succeeds (engine semantics)')
  T.check(C.readReal(C.realOf(b)) == 'new' and not FS:fileExists(a), 'FS stub: the destination replaced, the source gone')
  T.check(FS:renameFile(gone, b) == -1 and C.readReal(C.realOf(b)) == 'new', 'FS stub: a missing source fails and keeps the destination')
  FS:removeFile(b)
  C.renames = r0
end

local R = require('beamngEarth/rimskirt')
local N = 512
local TER = '/temp/beamngEarth/s1/hm_1_0_0_1.ter'
C.writeTer(TER, N, function(i, j) return 2000 + i + j end)
local TPL = #C.readReal(C.TPL_DIR .. 'rim_512.cdae')
local clock, open = 0, C.vopen
local function init()
  R.init({ isRenderEnabled = function() return true end, inViewFrame = function() return false end,
    now = function() return clock end, open = function(p, m) return open(p, m) end, templateDir = C.TPL_DIR,
    readFile = C.readReal, decodeJson = J.decode })
end
init()
local free = { try = function() return true end, charge = function() end }
local function info(maxH, extra)
  local t = { terPath = TER, N = N, sq = 2, x0 = -512, y0 = -512, zBase = -20, maxH = maxH or 2048, session = 's1', aid = 1 }
  for k, v in pairs(extra or {}) do t[k] = v end
  return t
end
local function live() return #S.liveOf('TSStatic') end
local function visible()
  local n = 0
  for _, o in ipairs(S.liveOf('TSStatic')) do if not o.hidden then n = n + 1 end end
  return n
end
local function fresh() R.clear(true); R._reset(); clock = clock + R.WRITE_WINDOW_MS + 1; open = C.vopen end

------------------------------------------------------------------------------------------
-- P2-1: the second .ter open fails
do
  fresh()
  local terOpens = 0
  open = function(p, m)
    if p:find('%.ter$') then
      terOpens = terOpens + 1
      if terOpens == 2 then return nil end
    end
    return C.vopen(p, m)
  end
  R.onInstall(info(3000))
  local seen = {}
  C.sides(R, free, 4, function() seen[#seen + 1] = visible() end)
  local anyVis = false
  for _, v in ipairs(seen) do if v ~= 0 then anyVis = true end end
  T.check(#seen > 0 and not anyVis, 'failed 2nd .ter open: no side ever visible (' .. table.concat(seen, ',') .. ')')
  local st = R.state()
  T.check(st.cur == nil and live() == 0 and st.holders == 0 and not R._rimPending and st.abandoned == 1,
    'the generation abandoned: no object, no holder, nothing pending')
  -- a good generation after it: hidden while building, all four shown together
  open = C.vopen
  R.onInstall(info(3001))
  seen = {}
  local early = 0         -- (visible objects at any unit before the last side finished)
  local function watch() if R.state().cur and R.state().cur.queued > 0 then early = math.max(early, visible()) end end
  for _ = 1, 4 do C.sides(R, free, 1, watch); seen[#seen + 1] = visible() end
  T.check(early == 0, 'complete generation: nothing visible at any unit before the last side')
  T.check(table.concat(seen, ',') == '0,0,0,4', 'complete generation: 0,0,0 then all 4 at once (' .. table.concat(seen, ',') .. ')')
  -- reinstall with equal content but render shown: reused sides stay hidden until the generation completes
  R.onInstall(info(3001, { x0 = 0 }))
  seen = {}
  for _ = 1, 4 do C.sides(R, free, 1, watch); seen[#seen + 1] = visible() end
  T.check(R.state().reused >= 2 and seen[1] == 0 and seen[3] == 0 and seen[4] == 4, 'reused sides hidden until complete ('
    .. table.concat(seen, ',') .. ')')
end

-- P2-1: an all-hole side is intentionally empty (no failure): the other three shown
do
  fresh()
  local HT = '/temp/beamngEarth/s1/hm_1_0_0_2.ter'
  C.writeTer(HT, N, function(i, j) return 2000 + i end,
    function(i, j) return (j <= 1 or j == N - 1 or i == 0 or i == N - 1) and 255 or 3 end)   -- S material line holed
  R.onInstall(info(2048, { terPath = HT }))
  C.sides(R, free, 4)
  local st = R.state()
  T.check(st.cur and st.cur.done and st.cur.sides.S == false and live() == 3 and visible() == 3 and st.abandoned == 0,
    'all-hole S side: empty, not a failure; the other 3 shown')
end

-- P2-1: the write window full mid-generation: deferred sides, nothing visible until all four are written
do
  fresh()
  local cap0 = R.WRITE_CAP_BYTES
  R.WRITE_CAP_BYTES = 2 * TPL
  R.onInstall(info(4000))
  local maxVis = 0
  C.sides(R, free, 4, function() maxVis = math.max(maxVis, visible()) end)
  T.check(R.state().deferring and maxVis == 0 and R.state().cur.queued == 2, 'window full after 2 sides: none visible')
  clock = clock + R.WRITE_WINDOW_MS + 1
  C.sides(R, free, 4)
  T.check(visible() == 4 and R.state().cur.done, 'window passed: all 4 shown together')
  R.WRITE_CAP_BYTES = cap0
end

------------------------------------------------------------------------------------------
-- P2-2: addObject raises on the 2nd side: the registered object is recorded and deleted with its generation
do
  fresh()
  local mg, adds = scenetree.MissionGroup, 0
  local realAdd = mg.addObject
  mg.addObject = function(self, o) adds = adds + 1; if adds == 2 then error('addObject boom') end; return realAdd(self, o) end
  R.onInstall(info(5000))
  C.sides(R, free, 4)
  T.check(live() == 0 and R.state().holders == 0 and R.state().cur == nil, 'addObject raised: no unrecorded object left')
  R.clear(true)
  T.check(live() == 0 and R.state().holders == 0, 'after clear(true): no surviving TSStatic, no holder')
  mg.addObject = realAdd
end

-- P2-2: a retired object's delete raises: kept retired, its path held, not reused as a free path
do
  fresh()
  R.onInstall(info(5100)); C.sides(R, free, 4)
  local victim = S.liveOf('TSStatic')[1]
  local realDel = victim.delete
  victim.delete = function() error('delete boom') end
  R.onInstall(info(5101)); C.sides(R, free, 4); R.step(free)
  local st = R.state()
  T.check(st.retired == 1 and S.objects[victim.id] ~= nil and st.deleteFails >= 1, 'failed delete: entry kept retired')
  local heldByVictim = false
  for _, o in ipairs(S.liveOf('TSStatic')) do
    if o ~= victim and o.fields.shapeName == victim.fields.shapeName then heldByVictim = true end
  end
  T.check(not heldByVictim and st.holders == 5, 'its path stays held (no other object loads it)')
  for _ = 1, 5 do R.step(free) end
  T.check(not R._rimPending, 'a delete failing DELETE_TRIES times stops asking for units')
  victim.delete = realDel
  R.clear(true)
  T.check(live() == 0 and R.state().retired == 0 and R.state().holders == 0, 'clear: deleted once it works')
end

------------------------------------------------------------------------------------------
-- P2-3: four refused renames: their .tmp bytes counted in the window
do
  fresh()
  local realRename = FS.renameFile
  FS.renameFile = function() return -1 end
  for k = 1, 4 do R.onInstall(info(6000 + k)); C.sides(R, free, 1) end
  local st = R.state()
  T.check(st.windowBytes == 4 * TPL and st.failedWrites == 4 and st.writes == 0,
    'refused renames counted: ' .. st.windowBytes .. ' B in the window (4 x ' .. TPL .. ')')
  T.check(#C.virtualFiles(R.POOL_DIR, 'rim_') == 0, 'no .tmp left behind')
  FS.renameFile = realRename
end

------------------------------------------------------------------------------------------
-- P2-4: the .ter path confined to the install's own session and the server's names
do
  fresh()
  local function rejects(p, sess) return R.onInstall(info(2048, { terPath = p, session = sess or 's1' })) == nil end
  T.check(rejects('/temp/beamngEarth/s2/hm_1_0_0_2.ter'), "session 's1' with an s2 path rejected")
  T.check(rejects(TER, nil) == false and R.state().cur ~= nil, 'control: its own session accepted')
  T.check(R.onInstall(info(2048, { session = false })) == nil, 'no session: rejected')
  T.check(rejects('/temp/beamngEarth/s1/block_0_0.ter'), 'a name off the server grammar rejected')
  T.check(rejects('/temp/beamngEarth/s1\\hm_1_0_0_1.ter'), 'backslash rejected')
  T.check(rejects('/temp/beamngEarth/s1/hm_1_0_0_1.ter\n'), 'control character rejected')
  T.check(rejects('/temp/beamngEarth/s1/sub/hm_1_0_0_1.ter'), 'a deeper folder rejected')
  T.check(R.validTerPath('/temp/beamngEarth/s1/hm_3_-512_256_17_wet.ter', 's1'), 'the rewet copy (_wet.ter) accepted')
  T.check(R.validTerPath('/temp/beamngEarth/20261217-101500-ab12/hm_3_-512_256_17.ter', '20261217-101500-ab12'),
    'a real session id accepted')
end

------------------------------------------------------------------------------------------
-- P2-6: a leftover the sweep cannot delete: counted, and the hard bound refuses writes past it
do
  fresh()
  local LEFT = R.POOL_DIR .. 'rim_stuck.cdae'
  local f = assert(io.open(C.realOf(LEFT), 'wb')); f:write(string.rep('z', 3 * TPL)); f:close()
  local realRemove = FS.removeFile
  FS.removeFile = function(self, p) if p == LEFT then return end; return realRemove(self, p) end
  local max0 = R.MAX_POOL_BYTES
  R.MAX_POOL_BYTES = 4 * TPL
  T.check(R.sweepPool() == 0 and FS:fileExists(LEFT), 'sweep: the undeletable leftover is not counted as deleted')
  T.check(R.state().leftover == 3 * TPL and R.state().footprint == 3 * TPL, 'its bytes stay in the footprint')
  R.onInstall(info(7000)); C.sides(R, free, 4)
  T.check(R.state().refused >= 1 and R.state().writes == 0 and live() == 0, 'a write past the bound refused')
  -- the sweep that fails to list: the pool's own names still checked
  local realFind = FS.findFiles
  FS.findFiles = function() error('no listing') end
  local own = R.poolPath('S', 'a')
  local g = assert(io.open(C.realOf(own), 'wb')); g:write('x'); g:close()
  T.check(R.sweepPool() == 1 and not FS:fileExists(own), 'listing failed: the pool names still swept')
  FS.findFiles = realFind
  FS.removeFile = realRemove
  T.check(R.sweepPool() == 1 and R.state().leftover == 0, 'deletable again: swept, accounting cleared')
  R.MAX_POOL_BYTES = max0
end

------------------------------------------------------------------------------------------
-- P3: sidecar field identity, checked seeks
do
  local bytes = C.readReal(C.TPL_DIR .. 'rim_512.cdae')
  local sc = J.decode(C.readReal(C.TPL_DIR .. 'rim_512.json'))
  T.check(pcall(R.validateTemplate, bytes, sc, N), 'control: the committed pair validates')
  sc.offsets.verts, sc.offsets.norms = sc.offsets.norms, sc.offsets.verts
  T.check(not pcall(R.validateTemplate, bytes, sc, N), 'swapped verts / norms offsets rejected')
  local function badSeek(p, m)
    local h = C.vopen(p, m)
    return { read = function(_, n) return h:read(n) end, close = function() return h:close() end,
      seek = function(_, whence, at) if whence == 'set' and at > 5 then return nil end; return h:seek(whence, at) end }
  end
  T.check(not pcall(R.readTerLines, TER, N, 'W', badSeek), 'a failed seek raises')
end

------------------------------------------------------------------------------------------
-- split r1 (Codex P2-3): publication is all or nothing
local function objOf(side)
  for _, o in ipairs(S.liveOf('TSStatic')) do if o.name and o.name:find('_' .. side .. '$') then return o end end
end
-- W's setHidden(false) raises at publication: S and N (shown first) hidden again, the generation abandoned
do
  fresh()
  R.onInstall(info(8000)); C.sides(R, free, 3)
  local w = objOf('W')
  w.setHidden = function(self, h) if h == false then error('setHidden boom') end; self.hidden = h end
  local dels = {}
  for _, o in ipairs(S.liveOf('TSStatic')) do dels[o] = o.delete; o.delete = function() error('delete boom') end end
  local maxVis = 0
  C.sides(R, free, 1, function() maxVis = math.max(maxVis, visible()) end)
  local st = R.state()
  T.check(st.cur == nil and st.abandoned == 1, 'show raised: the generation abandoned')
  T.check(maxVis <= 2 and visible() == 0 and live() == 3 and st.retired == 3 and st.holders == 3,
    'show raised: S, N hidden again, the 3 undeletable kept retired with their paths held, E deleted (vis '
    .. visible() .. ', retired ' .. st.retired .. ')')
  for o, d in pairs(dels) do o.delete = d end
  R.clear(true)
  T.check(live() == 0 and R.state().holders == 0, 'then deletable: clear(true) leaves nothing')
end
-- an object missing at publication: nothing shown, abandoned
do
  fresh()
  R.onInstall(info(8100)); C.sides(R, free, 3)
  objOf('S'):delete()
  local maxVis = 0
  C.sides(R, free, 1, function() maxVis = math.max(maxVis, visible()) end)
  local st = R.state()
  T.check(maxVis == 0 and st.cur == nil and live() == 0 and st.holders == 0 and st.abandoned == 1,
    'a missing object: nothing ever shown, the generation abandoned, nothing left')
end
-- setShown(true) after a hide, N's setHidden raising: abandoned, nothing visible
do
  fresh()
  R.onInstall(info(8200)); C.sides(R, free, 4)
  T.check(visible() == 4, 'control: built and shown')
  R.setShown(false)
  T.check(visible() == 0, 'setShown(false): hidden')
  local n = objOf('N')
  n.setHidden = function(self, h) if h == false then error('setHidden boom') end; self.hidden = h end
  R.setShown(true)
  local st = R.state()
  T.check(visible() == 0 and st.cur == nil and live() == 0 and st.holders == 0, 'setShown raising: abandoned, none visible')
end

------------------------------------------------------------------------------------------
-- split r1 (Codex P2-4): registration ownership
local realCreate = createObject
local function onNthTSStatic(k, fn)
  local c = 0
  createObject = function(cls, ...)
    local o = realCreate(cls, ...)
    if cls == 'TSStatic' then c = c + 1; if c == k then fn(o) end end
    return o
  end
end
-- registerObject returns false on the 2nd side: the object deleted, the path released, abandoned
do
  fresh()
  local deleted = false
  onNthTSStatic(2, function(o)
    o.registerObject = function() return false end
    local d = o.delete
    o.delete = function(self) deleted = true; return d(self) end
  end)
  R.onInstall(info(8300)); C.sides(R, free, 4)
  createObject = realCreate
  local st = R.state()
  T.check(deleted and st.cur == nil and live() == 0 and st.holders == 0 and st.abandoned == 1,
    'registerObject false: deleted, path released, generation abandoned')
end
-- getID raises after a successful registration: deleted through its reference, nothing unrecorded left
do
  fresh()
  onNthTSStatic(2, function(o) o.getID = function() error('getID boom') end end)
  R.onInstall(info(8400)); C.sides(R, free, 4)
  createObject = realCreate
  local st = R.state()
  T.check(st.cur == nil and live() == 0 and st.holders == 0, 'getID raised: the registered object deleted, no holder')
end
-- getID raises and its delete raises too: owned (retired, path held), never overwritten; deleted once it works
do
  fresh()
  local victim
  onNthTSStatic(2, function(o)
    victim = o
    o.getID = function() error('getID boom') end
    o.delete = function() error('delete boom') end
  end)
  R.onInstall(info(8500)); C.sides(R, free, 4)
  createObject = realCreate
  local st = R.state()
  local vpath = victim.fields.shapeName
  T.check(st.cur == nil and st.retired == 1 and st.holders == 1 and S.objects[victim.id] == victim,
    'getID + delete raised: kept retired, its path held')
  R.onInstall(info(8501)); C.sides(R, free, 4)
  local reused = false
  for _, o in ipairs(S.liveOf('TSStatic')) do if o ~= victim and o.fields.shapeName == vpath then reused = true end end
  T.check(R.state().cur and R.state().cur.done and not reused, 'the next generation never writes the held path')
  victim.delete = function(self) S.objects[self.id] = nil end
  R.clear(true)
  T.check(live() == 0 and R.state().holders == 0 and R.state().retired == 0, 'deletable again: clear(true) frees it')
end

------------------------------------------------------------------------------------------
-- split (tq566): write and register are separate units; abandoned in between, the pending path is released
local function toUnit(name)
  for _ = 1, 500 do
    local st = R.state()
    if st.cur and st.cur.nextUnit == name then return true end
    R.step(free)
  end
  return false
end
do
  fresh()
  R.onInstall(info(8600))
  T.check(toUnit('register'), 'reached a register unit')
  local st = R.state()
  T.check(st.holders == 1 and st.writes == 1 and live() == 0, 'written, held (pending), no object yet')
  local pooled = C.virtualFiles(R.POOL_DIR, 'rim_')
  R.onInstall(info(8601))       -- superseded between write and register
  st = R.state()
  T.check(st.holders == 0 and live() == 0 and st.footprint == TPL and #pooled == 1,
    'superseded: the pending path released, its file still counted (' .. st.footprint .. ' B)')
  C.sides(R, free, 4)
  T.check(R.state().cur.done and live() == 4 and visible() == 4 and R.state().holders == 4, 'the next generation builds')
  R.onInstall(info(8602))
  T.check(toUnit('register'), 'reached a register unit again')
  R.clear(true)                 -- level end while pending
  T.check(R.state().holders == 0 and live() == 0 and #C.virtualFiles(R.POOL_DIR, 'rim_') == 0,
    'clear(true) while pending: released and swept, nothing on disk')
end

------------------------------------------------------------------------------------------
-- split r1 (Codex P2-5): a raised open / write / close / rename: the .tmp cleaned up, the bytes in the window
local function tmpWrapper(how)
  return function(p, m)
    if not p:find('%.tmp$') then return C.vopen(p, m) end
    if how == 'open' then error('open boom') end
    local h = C.vopen(p, m)
    return {
      write = function(_, ...) h:write(...); if how == 'write' then error('write boom') end; return true end,
      close = function() h:close(); if how == 'close' then error('close boom') end; return true end,
    }
  end
end
for _, how in ipairs({ 'open', 'write', 'close', 'rename' }) do
  fresh()
  local realRename = FS.renameFile
  if how == 'rename' then FS.renameFile = function() error('rename boom') end
  else open = tmpWrapper(how) end
  R.onInstall(info(8700)); C.sides(R, free, 4)
  FS.renameFile = realRename
  open = C.vopen
  local st = R.state()
  local want = how == 'open' and 0 or TPL
  T.check(st.cur == nil and st.failedWrites == 1 and st.writes == 0 and live() == 0 and st.holders == 0,
    how .. ' raised: a failed write, the generation abandoned')
  T.check(#C.virtualFiles(R.POOL_DIR, 'rim_') == 0 and st.leftover == 0, how .. ' raised: no .tmp left')
  T.check(st.windowBytes == want and st.written == want, how .. ' raised: ' .. st.windowBytes .. ' B in the window (want '
    .. want .. ')')
end

------------------------------------------------------------------------------------------
-- P2-5: core's load reads the setting settings.lua holds; off stops terrain's forwarding, the governor forgets 'rim'
do
  R.clear(true)
  package.loaded['beamngEarth/rimskirt'] = nil
  local terrain = require('beamngEarth/terrain')
  local core = require('beamngEarth/core')
  local calls = {}
  local fake = { _rimPending = false }
  function fake.init() end
  function fake.sweepPool() end
  function fake.clear() calls[#calls + 1] = 'clear' end
  function fake.setShown() calls[#calls + 1] = 'setShown' end
  package.loaded['beamngEarth/rimskirt'] = fake
  beamngEarth_settings = { get = function(k) if k == 'rimSkirt' then return true end end }
  core._rim = nil                                   -- (as after a core-only unload)
  local ok, err = pcall(core.onExtensionLoaded)
  T.check(ok, 'core.onExtensionLoaded runs: ' .. tostring(err))
  T.check(core._rim == fake and fake.active == true, 'core reload re-reads rimSkirt = true: the module taken')
  local was = terrain.isRenderEnabled()
  terrain.setRenderEnabled(not was)
  T.check(calls[#calls] == 'setShown', 'on: terrain forwards render changes')
  core.setRimSkirt(false)
  T.check(fake.active == false and core._rim == nil, 'off: inactive, dropped')
  local n = #calls
  terrain.setRenderEnabled(was)
  T.check(#calls == n, 'off: terrain forwards nothing to the cached module')
  beamngEarth_settings = { get = function() return false end }
  core._rim = nil
  pcall(core.onExtensionLoaded)
  T.check(core._rim == nil, 'setting off: core load takes nothing')
  beamngEarth_settings = nil
  package.loaded['beamngEarth/rimskirt'] = nil
end
do
  local governor = require('beamngEarth/governor')
  local now = 0
  local g = governor.new({ clock = function() return now end })
  g:try('rim'); g:charge('rim', 40)
  local inflated = g:maxUnit()
  g:forget('rim')
  T.check(inflated >= 4 and g.used.rim == nil and g.est.rim == governor.PRIOR.rim and g:maxUnit() < inflated,
    'governor forget: rim out of maxUnit, its estimate back to the prior')
end

C.cleanup()
T.done('test_rimskirt_failures')
