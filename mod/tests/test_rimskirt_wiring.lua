-- luajit mod/tests/test_rimskirt_wiring.lua  (tq566 PART 2: core.lua's rim skirt hooks)
-- The rimSkirt setting off: rimskirt.lua never required, no call reaches it. On: the block installs (holed / PNG-only /
-- failed) reach onInstall / onLoadFail, the tri-state st.groundHoled, the rewet promotion (only from a known false and
-- the same install: PNG fallback -> failed import -> rewet => no rim), the anchor switch, the view frame, off again.
-- And the real governor with 'rim' charged (fake clock): a unit runs with demand, none without (negative control).
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
dofile(dir .. '/stubs.lua')
require('beamngEarth/lattice').configure(1024, 2.0)
require('beamngEarth/follow').configure()
local terrain = require('beamngEarth/terrain')
local governor = require('beamngEarth/governor')
local core = require('beamngEarth/core')
local st = core._state()

-- a recording stand-in for rimskirt.lua (its own logic: test_rimskirt_smoke.lua)
local log_ = {}
local fake = { _rimPending = false, gen = 0 }
local function rec(name) return function(...) log_[#log_ + 1] = { name, ... } end end
function fake.init(ctx) fake.ctx = ctx; log_[#log_ + 1] = { 'init' } end
function fake.onInstall(info) fake.gen = fake.gen + 1; log_[#log_ + 1] = { 'onInstall', info }; return fake.gen end
fake.onLoadFail, fake.onAnchor, fake.setShown, fake.clear, fake.step =
  rec('onLoadFail'), rec('onAnchor'), rec('setShown'), rec('clear'), rec('step')
local function last() return log_[#log_] or {} end
local function count(name) local n = 0; for _, e in ipairs(log_) do if e[1] == name then n = n + 1 end end; return n end

T.check(package.loaded['beamngEarth/rimskirt'] == nil, 'core loaded: rimskirt.lua not required')
T.check(core._rim == nil and core._rimPending == false, 'off by default: no module, no demand')

local function block(cx, ter)
  return { cx = cx, cy = 0, zBase = -64, ter = ter, heightmap = '/temp/beamngEarth/s1/hm.png' }
end
local function install(tr, holed)
  st.blockLoads = (st.blockLoads or 0) + 1
  st.blockMsg = tr
  st.block = { cx = tr.cx, cy = tr.cy }
  core._groundInstalled(tr, 7, holed, -1024, -1024, 2.0, 512)
end
st.anchorId, st.sessionId, st.anchorSession, st.inOurLevel = 7, 's1', 's1', true

-- off: the state is kept, nothing reaches a module
local b1 = block(0, '/temp/beamngEarth/s1/hm_7_0_0_1.ter')
install(b1, true)
T.check(st.groundHoled == true and st.groundMsg == b1 and st.groundInfo == nil, 'off: holed recorded, no info table')
T.check(package.loaded['beamngEarth/rimskirt'] == nil and #log_ == 0, 'off: rimskirt never required')
core._groundFailed()
T.check(st.groundHoled == nil and #log_ == 0, 'off: a failure sets nil, nothing called')

-- on: the module required once, the block in use (holed, current) gets its rim at once
install(b1, true)
package.loaded['beamngEarth/rimskirt'] = fake
T.check(core.setRimSkirt(true) == true and core._rim == fake, 'on: the module taken')
T.check(log_[1][1] == 'init' and fake.ctx.isRenderEnabled == terrain.isRenderEnabled
  and fake.ctx.inViewFrame == core.inViewFrame, 'init with the terrain / view frame callbacks')
local e = last()
T.check(e[1] == 'onInstall' and e[2].terPath == b1.ter and e[2].N == terrain.SIZE and e[2].x0 == -1024
  and e[2].y0 == -1024 and e[2].sq == 2.0 and e[2].maxH == 512 and e[2].zBase == -64 and e[2].aid == 7
  and e[2].session == 's1', 'the current holed block: onInstall with its info')
T.check(core._rimLastGen == 1, 'its generation kept for the anchor switch')
fake.ctx.onPending(true)
T.check(core._rimPending == true, 'onPending mirrors the demand into core (beginFrame)')
fake.ctx.onPending(false)
local n = #log_
core.setRimSkirt(true)
T.check(#log_ == n, 'on twice: nothing again')

-- a holed install: a new generation; a PNG-only install and a failure: onLoadFail
install(block(256, '/temp/beamngEarth/s1/hm_7_256_0_2.ter'), true)
T.check(last()[1] == 'onInstall' and core._rimLastGen == 2, 'holed install: a new generation')
install(block(512, '/temp/beamngEarth/s1/hm_7_512_0_3.ter'), false)
T.check(last()[1] == 'onLoadFail' and st.groundHoled == false and core._rimLastGen == nil,
  'PNG-only install: the old rim goes, holed false')

-- the rewet promotion: from false on the same install => a new generation
local saved = { terrain.wetDirty, terrain.wetPending, terrain.get, terrain.reswap }
local reswapOk = true
terrain.wetPending = function() return true end
terrain.get = function() return { getField = function() return st.blockMsg.ter end } end
terrain.reswap = function() return reswapOk end
local function rewet() terrain.wetDirty = true; return core._rewetBlock(true) end
local okc = FS.copyFile
FS.copyFile = function() return true end
local r = rewet()
T.check(r == 'rewet' and st.groundHoled == true and last()[1] == 'onInstall' and core._rimLastGen == 3,
  'PNG-only then a rewet with its .ter: promoted, a new generation (' .. tostring(r) .. ')')
n = #log_
rewet()
T.check(#log_ == n and st.groundHoled == true, 'a rewet of a holed block: nothing new')
-- PNG fallback -> a failed import at the same centre -> a successful rewet => no rim
install(block(768, '/temp/beamngEarth/s1/hm_7_768_0_4.ter'), false)
core._groundFailed()
T.check(st.groundHoled == nil and last()[1] == 'onLoadFail', 'failed import: unknown, the rim goes')
n = #log_
r = rewet()
T.check(r == 'rewet' and st.groundHoled == nil and #log_ == n, 'then a rewet: no promotion, no rim')
-- a rewet after another load counted (blockLoads moved past the record): no promotion either
install(block(1024, '/temp/beamngEarth/s1/hm_7_1024_0_5.ter'), false)
st.blockLoads = st.blockLoads + 1
n = #log_
rewet()
T.check(st.groundHoled == false and #log_ == n, 'a stale record (blockLoads moved): no promotion')
FS.copyFile = okc
terrain.wetDirty, terrain.wetPending, terrain.get, terrain.reswap = saved[1], saved[2], saved[3], saved[4]

-- the anchor switch and the view frame
core._rimAnchor(5, 9)
T.check(last()[1] == 'onAnchor' and last()[2] == 5 and last()[3] == 9, 'onAnchor(gen, aid) passed on')
core._rimAnchor(nil, 9)
T.check(last()[1] == 'onAnchor' and last()[2] == nil, 'onAnchor(nil): clears (view rebase / failed import)')
st.viewFrame = { vehicles = {} }
core._leaveViewFrame()
T.check(last()[1] == 'setShown' and last()[2] == terrain.isRenderEnabled(), 'view frame left: shown from the terrain')

-- the terrain's render flag: setShown on a real change only, and never with the module unloaded
local was = terrain.isRenderEnabled()
n = count('setShown')
terrain.setRenderEnabled(not was)
T.check(count('setShown') == n + 1 and last()[2] == (not was), 'a real render change: setShown')
terrain.setRenderEnabled(not was)
T.check(count('setShown') == n + 1, 'unchanged: no call')
terrain.setRenderEnabled(was)

-- the block in use named again with its short banks' rock (the setting turned on after it came): the rim alone takes it
local lb = block(1152, '/temp/beamngEarth/s1/hm_7_1152_0_9.ter')
install(lb, true)
n = count('onInstall')
local banks = '/temp/beamngEarth/s1/hm_7_1152_0_9_banks.cdae'
core._banksLate({ ter = '/temp/beamngEarth/s1/hm_7_0_0_1.ter', cutBanks = banks })
core._banksLate({ ter = lb.ter })
T.check(count('onInstall') == n and lb.cutBanks == nil, 'another block\'s, or none: nothing')
core._banksLate({ ter = lb.ter, cutBanks = banks })
T.check(count('onInstall') == n + 1 and lb.cutBanks == banks and core._rimLastGen == fake.gen,
  'its banks: a new rim generation, no ground load')
core._banksLate({ ter = lb.ter, cutBanks = banks })
T.check(count('onInstall') == n + 1, 'again: nothing new')

-- a raising module never raises into core
fake.onInstall = function() error('boom') end
local okI = pcall(install, block(1280, '/temp/beamngEarth/s1/hm_7_1280_0_6.ter'), true)
T.check(okI and core._rimLastGen == nil, 'a raising onInstall: caught, no generation')

-- off again: cleared with its material, dropped
core.setRimSkirt(false)
T.check(last()[1] == 'clear' and last()[2] == true and core._rim == nil and core._rimPending == false, 'off: clear(true), dropped')
n = #log_
install(block(1536, '/temp/beamngEarth/s1/hm_7_1536_0_7.ter'), true)
core._groundFailed()
core._rimAnchor(1, 1)
T.check(#log_ == n, 'off again: nothing reaches the module')
package.loaded['beamngEarth/rimskirt'] = nil

-- the real governor, fake clock: 'rim' has its prior; a unit runs with demand, none without (negative control)
T.check(type(governor.PRIOR.rim) == 'number' and governor.PRIOR.rim > 0 and governor.PRIOR.rim <= 5,
  'governor PRIOR rim set, at most 5 ms (the split units, tq566)')
-- (core: gov:beginFrame(... or M._rimPending); the step charges 'rim' through gov:try / gov:charge, rimskirt.runUnit)
local function frames(demand, k)
  local now = 0
  local g = governor.new({ clock = function() return now end })
  local ran = 0
  for _ = 1, k do
    now = now + 11.5
    g:beginFrame(demand, 11.5)
    if g:try('rim') then now = now + 4; g:charge('rim', 4); ran = ran + 1 end
  end
  return ran
end
local withDemand, without = frames(true, 30), frames(false, 30)
T.check(withDemand > 0 and withDemand < 30, 'with demand: rim units run, paced (' .. withDemand .. ' of 30 frames)')
T.check(without == 0, 'without demand (negative control): none')

T.done('test_rimskirt_wiring')
