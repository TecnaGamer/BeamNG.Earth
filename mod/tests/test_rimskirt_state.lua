-- nice -n 19 luajit mod/tests/test_rimskirt_state.lua
-- rimskirt generation / ownership state machine (tq566) and flag-OFF zero cost.
--  * onInstall / onAnchor / onLoadFail / rollback sequences, the rim-local generation counter, a failed rollback that
--    stands keeps the installed generation, any loadBlock failure clears the rim;
--  * flag OFF: requiring and init()ing the module, and step() with nothing installed, touch no file and no engine call.
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local C = dofile(dir .. '/rimtest_common.lua')
local S = dofile(dir .. '/stubs.lua')
local J = dofile(dir .. '/minijson.lua')

------------------------------------------------------------------------------------------
-- flag OFF: zero cost. Counters on every door the module could use; a FRESH require so load-time work counts too.
local N = 512
local cnt = { io = 0, fs = 0, create = 0, scene = 0, ctx = 0 }
local realOpen, realCreate = io.open, rawget(_G, 'createObject')
io.open = function(...) cnt.io = cnt.io + 1; return realOpen(...) end
FS = setmetatable({}, { __index = function(_, k) cnt.fs = cnt.fs + 1; return function() return false end end })
createObject = function(...) cnt.create = cnt.create + 1; return realCreate(...) end
package.loaded['beamngEarth/rimskirt'] = nil
local R0 = require('beamngEarth/rimskirt')
T.check(cnt.io == 0 and cnt.fs == 0 and cnt.create == 0, 'require: no file / FS / engine call')
local function ctxCall(name) return function() cnt.ctx = cnt.ctx + 1 end end
R0.init({
  isRenderEnabled = ctxCall(), inViewFrame = ctxCall(), onPending = ctxCall(), log = ctxCall(), now = ctxCall(),
  open = function() cnt.ctx = cnt.ctx + 1 end, readFile = ctxCall(), decodeJson = ctxCall(),
})
T.check(cnt.io == 0 and cnt.fs == 0 and cnt.create == 0 and cnt.ctx == 0, 'init: no file, FS, engine or ctx call')
local tried = 0
local gov = { try = function() tried = tried + 1; return true end, charge = function() tried = tried + 100 end }
for _ = 1, 50 do T.check(R0.step(gov) == false, 'idle step is false') end
T.check(tried == 0 and cnt.io == 0 and cnt.fs == 0 and cnt.create == 0 and cnt.ctx == 0, '50 idle steps: no governor, file, FS, engine or ctx call')
T.check(R0._rimPending == false and R0.state().cur == nil and R0.state().retired == 0, 'idle state')
R0.setShown(true); R0.setShown(false)                       -- terrain callbacks while the flag is off
R0.onAnchor(nil); R0.onLoadFail(); R0.clear(false)          -- core's hooks with no rim
-- setShown reads core's inViewFrame() boolean (a plain upvalue read, no engine call): at most 2 ctx reads allowed
T.check(cnt.io == 0 and cnt.fs == 0 and cnt.create == 0 and cnt.ctx <= 2 and tried == 0, 'hooks with no rim: no file/engine work')
io.open, createObject = realOpen, realCreate

------------------------------------------------------------------------------------------
-- state machine
C.installFS()
local R = require('beamngEarth/rimskirt')
local TS = '/temp/beamngEarth/s1/hm_1_0_0_1.ter'
C.writeTer(TS, N, function(i, j) return 2000 + i + j end)
local renderOn, pendLog = true, {}
local bank = TS:gsub('%.ter$', '_banks.cdae')
local data
local function read(path)
  if path == bank then return data end
  return C.readReal(path)
end
local function init()
  R.init({ isRenderEnabled = function() return renderOn end, inViewFrame = function() return false end,
    onPending = function(v) pendLog[#pendLog + 1] = v end, open = C.vopen, templateDir = C.TPL_DIR,
    readFile = read, decodeJson = J.decode })
end
init()
local function info(aid, maxH) return { terPath = TS, N = N, sq = 2, x0 = -512, y0 = -512, zBase = -20, maxH = maxH or 2048, session = 's1', aid = aid or 1 } end
local free = { try = function() return true end, charge = function() end }
local function pump(n) for _ = 1, n or 1 do R.step(free) end end
local function sides(n) C.sides(R, free, n) end
local function live() return #S.liveOf('TSStatic') end

-- rim-local counter: starts from the module's own count, +1 per onInstall (accepted or not), never core's numbers
local g1 = R.onInstall(info(1))
T.check(g1 == 1, 'first generation is 1')
sides(4)
T.check(live() == 4 and R.state().cur.gen == g1, 'g1 fully built')
local g2 = R.onInstall(info(1))
T.check(g2 == g1 + 1, 'counter +1')
T.check(R.onInstall({ terPath = '/bad', N = N, sq = 2, x0 = 0, y0 = 0, zBase = 0, maxH = 1 }) == nil and R.state().gen == g2 + 1,
  'rejected info: counter still moves, no rim')
T.check(R.state().cur == nil and live() == 0 and not R._rimPending, 'rejected info cleared everything')

-- a successful rollback is a new generation; the abandoned generation's queued / partial sides are cancelled + deleted
local a = R.onInstall(info(2))
sides(2)                                           -- g(a): S and N built, W / E queued
T.check(live() == 2 and R.state().cur.queued == 2, 'partial generation: 2 built, 2 queued')
local b = R.onInstall(info(3))                      -- rollback installs a new generation
T.check(b == a + 1 and R.state().cur.queued == 4 and R.state().cur.gen == b, 'rollback: new generation, fresh queue')
T.check(R.state().retired == 2, 'partial sides of the abandoned generation retired')
sides(4); pump(1)                                  -- 4 sides, then the delete unit
T.check(R.state().retired == 0 and live() == 4 and R.state().cur.aid == 3, 'abandoned partial deleted once the new one stands')
-- the abandoned generation can no longer claim the rim
R.onAnchor(a, 9)
T.check(R.state().cur == nil and live() == 0, 'onAnchor(abandoned gen) clears')

-- failed rollback that stands: core calls onAnchor with the generation still installed; the rim keeps, same counter
local c = R.onInstall(info(4))
sides(4)
local genBefore = R.state().gen
R.onAnchor(c, 5)
T.check(R.state().cur.gen == c and R.state().cur.aid == 5 and R.state().gen == genBefore and live() == 4,
  'failed rollback that stands keeps generation, new aid, counter untouched')
R.onAnchor(c)
T.check(R.state().cur.aid == 5 and live() == 4, 'onAnchor without aid keeps the aid')
-- an anchor switch whose own load installed nothing (view rebase / failed import): nil clears
R.onAnchor(nil)
T.check(R.state().cur == nil and live() == 0, 'onAnchor(nil) clears')
R.onAnchor(nil)
T.check(R.state().cur == nil, 'onAnchor(nil) twice is harmless')
R.onAnchor(c)
T.check(R.state().cur == nil and live() == 0, 'onAnchor(gen) with no rim stays empty')

-- any loadBlock failure clears the rim (built, partial, queued; also with a retired generation pending)
for _, steps in ipairs({ 0, 1, 4 }) do
  R.onInstall(info(1)); sides(steps)
  if steps == 4 then R.onInstall(info(1)); sides(1) end    -- retired old + partial new
  R.onLoadFail()
  T.check(R.state().cur == nil and R.state().retired == 0 and live() == 0 and not R._rimPending,
    'onLoadFail clears (steps ' .. steps .. ')')
end
-- after a failure a later success starts clean from the same counter
local d = R.onInstall(info(7))
T.check(d == R.state().gen and R.state().cur.queued == 4, 'install after failure starts a fresh queue')
-- a failure after a failed-rollback-kept onAnchor, in sequence
sides(4); R.onAnchor(d, 8); R.onLoadFail()
T.check(R.state().cur == nil and live() == 0, 'onAnchor then onLoadFail clears')

-- reinstall while render is off: retired objects wait until the new one is shown
R.clear(true)
renderOn = false
local e1 = R.onInstall(info(1)); sides(4)
local e2 = R.onInstall(info(1, 4096)); sides(4)        -- (other content: an equal side would reuse, test_rimskirt_cap)
T.check(R.state().retired == 4 and live() == 8 and not R._rimPending, 'not shown: retired kept, no pending work')
R.setShown(true)
T.check(R._rimPending, 'shown: retired delete is pending work')
pump(1)
T.check(R.state().retired == 0 and live() == 4 and not R._rimPending, 'retired deleted, pending cleared')
T.check(pendLog[#pendLog] == false, 'onPending mirrors the flag')

R.clear(true)
local with = info()
with.banks = bank
data = 'draw-only test mesh'
R.onInstall(with)
sides(5)
T.check(live() == 5 and R.state().cur.sides.banks, 'one bank overlay shared with this revision')
local bankId = R.state().cur.sides.banks
R.setShown(false)
T.check(scenetree.findObjectById(bankId).hidden, 'bank hidden with terrain')
R.setShown(true)
R.onInstall(with)
sides(5)
T.check(R.state().cur.sides.banks == bankId, 'same revision reuses its bank')
R.clear(true)
data = nil
R.onInstall(with)
sides(5)
T.check(live() == 4 and R.state().cur.done, 'missing optional mesh keeps all seam fillers')
with.banks = '/temp/beamngEarth/s2/hm_1_0_0_1_banks.cdae'
R.onInstall(with)
T.check(R.state().cur.queued == 4, 'no other session can supply bank geometry')
R.clear(true)
T.check(live() == 0 and #S.liveOf('Material') == 0, 'clear(true) leaves nothing')
T.check(S.calls.reloadCollision == nil, 'never reloads collision')
C.cleanup()
T.done('test_rimskirt_state')
