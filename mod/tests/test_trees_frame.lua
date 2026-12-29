-- luajit mod/tests/test_trees_frame.lua  (tq549 FIX A: trees.update's per-frame cost; its output unchanged)
-- A stubbed world of ~1,200 vegetation tiles and ~140 street-furniture tiles, driven through at 40 m/s (the perf
-- profile's Baltimore route speed) on a fake clock: the clock moves only with the frames' time and the Forest item
-- changes (CREATE_MS / REMOVE_MS each), never with the Lua time itself, so a pass's budget stops at the same item in
-- every run and on any machine. The spawn / remove sequence is recorded (shape, position, frame) and compared with the
-- golden one recorded from the code before tq549 (aaf350584): the same items made and removed, in the same order and
-- frames. Then the car stands still: an idle frame must make no Forest change, no engine call and (near) no garbage.
-- BENCH=1 prints the Lua time per pass instead of checking (not a test: timing).
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local S = dofile(dir .. '/stubs.lua')

-- the fake clock (ms): stopwatch.new() reads it, as trees' pass budget (M.clock) and its RECHECK_S timer do
local now = 0
package.loaded['beamngEarth/stopwatch'] = {
  new = function() local t0 = now; return function() return now - t0 end end,
  clock = function() local t0 = now; return function() return now - t0 end end,
}
local CREATE_MS, REMOVE_MS = 0.010, 0.004

local log = {}            -- the sequence: one string per Forest change / collision request
local hash = 2166136261   -- (FNV-1a over the sequence: the golden check)
local nLog = 0
local engineCalls = 0     -- createNewItem, removeItem, createObject, findObject(ById), setPosRot
local frame = 0
local RECORD = os.getenv('RECORD') == '1'
local function note(s)
  nLog = nLog + 1
  if RECORD and nLog <= 20 then log[#log + 1] = s end
  for i = 1, #s do hash = bit.bxor(hash, s:byte(i)); hash = bit.tobit(hash * 16777619) end
  hash = bit.bxor(hash, 10); hash = bit.tobit(hash * 16777619)
end
local function fmt(v) return string.format('%.2f', v) end
-- the Forests made and their setPosRot calls (frame, Forest id, transform): a second FNV hash, apart from the item
-- golden above (Codex tq549 r1 P3: an extra empty Forest, a spare the old code deferred, left the item hash equal)
local fhash, nForests, nPosRot = 2166136261, 0, 0
local function fnote(s)
  for i = 1, #s do fhash = bit.bxor(fhash, s:byte(i)); fhash = bit.tobit(fhash * 16777619) end
  fhash = bit.bxor(fhash, 10); fhash = bit.tobit(fhash * 16777619)
end

local items = 0
local realCreate = createObject
createObject = function(class)
  engineCalls = engineCalls + 1
  local o = realCreate(class)
  if class == 'Forest' then
    local fdata = {}
    function fdata:createNewItem(d, m, sc)
      engineCalls = engineCalls + 1
      now = now + CREATE_MS
      items = items + 1
      local it = { d = d, x = m.p.x, y = m.p.y }
      note(frame .. ' m ' .. tostring(d.name) .. ' ' .. fmt(m.p.x) .. ' ' .. fmt(m.p.y) .. ' ' .. fmt(m.p.z)
        .. ' ' .. (m.e and fmt(m.e.z) or 'c') .. ' ' .. fmt(sc))
      return it
    end
    function fdata:removeItem(it)
      engineCalls = engineCalls + 1
      now = now + REMOVE_MS
      items = items - 1
      note(frame .. ' r ' .. tostring(it.d.name) .. ' ' .. fmt(it.x) .. ' ' .. fmt(it.y))
    end
    function o:getData() return fdata end
    nForests = nForests + 1
    fnote(frame .. ' F ' .. tostring(o.id))
    local rawPosRot = o.setPosRot
    function o:setPosRot(x, y, z, qx, qy, qz, qw)
      engineCalls = engineCalls + 1
      nPosRot = nPosRot + 1
      fnote(string.format('%d P %s %.2f %.2f %.2f %.4f %.4f %.4f %.4f', frame, tostring(self.id), x, y, z, qx, qy, qz,
        qw))
      return rawPosRot(self, x, y, z, qx, qy, qz, qw)
    end
  end
  return o
end
local realFind, realFindId = scenetree.findObject, scenetree.findObjectById
scenetree.findObject = function(n) engineCalls = engineCalls + 1; return realFind(n) end
scenetree.findObjectById = function(id) engineCalls = engineCalls + 1; return realFindId(id) end
worldEditorCppApi = { createObject = function(class) return createObject(class) end }
Sim = { getDataBlockSet = function() return { addObject = function() end } end }
loadJsonMaterialsFile = function() end
MatrixF = function()
  return { setFromEuler = function(self, e) self.e = vec3(e); self.c = nil end,
           setColumn = function(self, c, v) self.e = nil end,
           setPosition = function(self, p) self.p = vec3(p) end }
end
-- the heading roads.lua keeps (+x: the car drives east) and its collision requests (part of the output)
package.loaded['beamngEarth/roads'] = {
  behindDir = function() return { x = 1, y = 0 } end,
  behindBy = function(p, d, cx, cy, half)
    return -((cx - p.x) * d.x + (cy - p.y) * d.y) - half * (math.abs(d.x) + math.abs(d.y))
  end,
  requestCollision = function(b)
    note(frame .. ' c ' .. (b and (fmt(b[1]) .. ' ' .. fmt(b[2]) .. ' ' .. fmt(b[4]) .. ' ' .. fmt(b[5])) or 'all'))
  end,
}

local trees = require('beamngEarth/trees')
-- (the passes' counts and goldens below were recorded with these groups' shapes of before the young temperate trees
-- and low bushes, which have their own test, test_shapes_temperate.lua: run on that catalogue)
for g, n in pairs({ deciduous = 14, conifer = 7, shrub = 7 }) do
  for i = #trees.CATALOG[g], n + 1, -1 do table.remove(trees.CATALOG[g], i) end
end

-- the world: a deterministic generator (an LCG), no math.random
local seed = 12345
local function rnd() seed = (seed * 1103515245 + 12345) % 2147483648; return seed / 2147483648 end
local VEG_GROUPS = { 'deciduous', 'conifer', 'shrub', 'rock', 'tuft', 'fern' }
local FURN_GROUPS = { 'door', 'hydrant', 'bin', 'bench', 'polelamp', 'stop', 'signal', 'fence', 'speed50' }
local function vegTile(tx, ty)
  local rows = {}
  local n = 100 + math.floor(rnd() * 900)
  if rnd() < 0.08 then n = 6500 end                 -- (a dense forest tile: over TILE_CAP's 6,000 near)
  for i = 1, n do
    local g = math.floor(rnd() * #VEG_GROUPS)
    local h = g <= 1 and (4 + rnd() * 20) or (0.5 + rnd() * 2)
    rows[i] = { g, tx * 256 + rnd() * 256, ty * 256 + rnd() * 256, 0, rnd() * 360, 1, h, rnd() }
  end
  return rows
end
local function furnTile(tx, ty)
  local rows = {}
  for i = 1, 40 + math.floor(rnd() * 60) do
    rows[i] = { math.floor(rnd() * #FURN_GROUPS), tx * 256 + rnd() * 256, ty * 256 + 120 + rnd() * 16, 0,
      rnd() * 360, 1, 2, rnd() }
  end
  return rows
end
-- the hiders a real drive has (they run for every tree row a pass looks at): town signs along the road (townsigns.lua:
-- the trees within CLEAR_M of each), and navgraph's switchable signal heads (trees.suppress: the static booms there)
local townsigns = require('beamngEarth/townsigns')
townsigns.register(trees, { townin_bench = { shape = '/temp/beamngEarth/t/townin_bench.dae', material = 'townin_bench' } })
do
  local signs = {}
  for x = -2400, 15000, 150 do signs[#signs + 1] = { 0, x, 124 + (x % 300 == 0 and 0 or 8), 0, 0, 1, 2, 0 } end
  townsigns.addSigns(trees, 1, signs, { 'townin_bench' })
  local heads = {}
  for x = -2400, 15000, 64 do heads[#heads + 1] = { x = x + 0.5, y = 127.5 } end
  local okN, ng = pcall(require, 'beamngEarth/navgraph')
  if okN and type(ng) == 'table' and ng.signalSuppress then
    trees.suppress = ng.signalSuppress(heads)
  else                                          -- (navgraph.lua's own before tq549, as it was inline)
    local grid = {}
    for _, h in pairs(heads) do grid[math.floor(h.x / 4) .. ',' .. math.floor(h.y / 4)] = true end
    trees.suppress = function(g, x, y)
      if g ~= 'signal' and g ~= 'signal_left' then return false end
      local cx, cy = math.floor(x / 4), math.floor(y / 4)
      for dx = -1, 1 do for dy = -1, 1 do if grid[(cx + dx) .. ',' .. (cy + dy)] then return true end end end
      return false
    end
  end
  trees.suppressGroups = { signal = true, signal_left = true }
end
for tx = -10, 60 do
  for ty = -8, 8 do trees.onRows(1, tx .. '_' .. ty, vegTile(tx, ty), VEG_GROUPS) end
  trees.onRows(1, 'p' .. tx .. '_0', furnTile(tx, 0), FURN_GROUPS)
end

local BENCH = os.getenv('BENCH') == '1'
local DT = 1 / 55
local passMs, passes, maxMs = 0, 0, 0
local function step(player, frameMs)
  frame = frame + 1
  now = now + DT * 1000
  local c0 = BENCH and os.clock()
  trees.update(1, player, nil, frameMs or trees.FRAME_MS, false, false)
  if BENCH then
    local ms = (os.clock() - c0) * 1000
    passMs, passes = passMs + ms, passes + 1
    if ms > maxMs then maxMs = ms end
  end
end

-- the drive: settle at the start (the world filled as after a load), then 40 m/s east for 2,500 frames (45 s, 1.8 km)
local p = { x = 0, y = 128, z = 0, speed = 0, vx = 0, vy = 0 }
for _ = 1, 600 do step(p, trees.LOADING_FRAME_MS) end
local settledLog, settledItems, settledForests = nLog, items, nForests
passMs, passes, maxMs = 0, 0, 0
local SPEED = 40
p.speed, p.vx = SPEED, SPEED
local DRIVE = tonumber(os.getenv('DRIVE') or '') or 2500
local function drive(nFrames)
  for _ = 1, nFrames do
    p.x = p.x + SPEED * DT
    step(p)
  end
end
local driveKb = 0
if BENCH then collectgarbage('collect'); collectgarbage('stop'); driveKb = collectgarbage('count') end
if BENCH and os.getenv('PROFILE') == '1' then
  local prof = require('jit.p')
  prof.start(os.getenv('PMODE') or 'Fl', '/tmp/claude-1000/s/029271729282/scratchpad/trees.prof')
  drive(DRIVE)
  prof.stop()
else
  drive(DRIVE)
end
if BENCH then
  driveKb = collectgarbage('count') - driveKb
  collectgarbage('restart')
  print(string.format('drive: %d frames, Lua %.3f ms/frame mean, max %.2f; made %d removed %d items %d log %d; '
    .. 'garbage %.1f KB/frame', passes, passMs / passes, maxMs, trees.made, trees.removed, items, nLog,
    driveKb / passes))
end
local driveHash, driveLog, driveItems = hash, nLog, items
local driveForests, drivePosRot, forestHash = nForests, nPosRot, fhash

-- standing still (the car stopped where it is): the passes left settle (the drive left ~2,500 frames of filling at
-- FRAME_MS), then idle frames
p.speed, p.vx = 0, 0
for _ = 1, 3000 do step(p) end
local idleLog = nLog
local e0 = engineCalls
-- (the compiler off: count() has its traces' memory too; 63 KB in all once on a CI runner)
if jit then jit.off(); jit.flush() end
collectgarbage('collect')
collectgarbage('stop')
local kb0 = collectgarbage('count')
local IDLE = 300
-- (the skipped passes - the car within RECHECK_M of the last pass - apart from the once-a-second recheck passes;
-- under 2 KB in all; the code before tq549 made 9.6 KB)
local skipped, skipKb, rechecks = trees.skipped or 0, 0, 0
for _ = 1, IDLE do
  local k0, s0 = collectgarbage('count'), trees.skipped or 0
  step(p)
  if (trees.skipped or 0) ~= s0 then skipKb = skipKb + collectgarbage('count') - k0
  elseif frame % trees.EVERY_N == 0 then rechecks = rechecks + 1 end
end
skipped = (trees.skipped or 0) - skipped
local dkb = collectgarbage('count') - kb0
collectgarbage('restart')
if jit then jit.on() end
local idleEngine = engineCalls - e0
if BENCH then
  print(string.format('idle: %d frames, %.1f KB garbage (skipped passes %.1f KB of it, %d recheck passes), %d engine '
    .. 'calls, %d changes', IDLE, dkb, skipKb, rechecks, idleEngine, nLog - idleLog))
  os.exit(0)
end
if RECORD then
  print(string.format('GOLDEN settled %d items %d; drive log %d items %d hash %d; first: %s',
    settledLog, settledItems, driveLog, driveItems, driveHash, log[1] or '-'))
  print(string.format('GOLDEN Forests: settled %d, after the drive %d; setPosRot %d; Forest hash %d',
    settledForests, driveForests, drivePosRot, forestHash))
end

-- golden (recorded on aaf350584 with RECORD=1, before any tq549 change)
local G = { settledLog = 29974, settledItems = 29914, driveLog = 130996, driveItems = 38646, driveHash = -384894126 }
-- (the Forests made and moved through the settle and the drive: recorded with RECORD=1 on aaf350584's trees.lua, the
-- old code's own trace, never this code's. No setPosRot in this drive: no rebase, no pool Forest reused)
G.settledForests, G.driveForests, G.drivePosRot, G.forestHash = 182, 586, 0, -882338664
T.check(G.settledLog == nil or settledLog == G.settledLog and settledItems == G.settledItems,
  'settled world: the same changes as before (' .. settledLog .. ', ' .. settledItems .. ' items)')
T.check(G.driveLog == nil or driveLog == G.driveLog and driveItems == G.driveItems and driveHash == G.driveHash,
  'the 40 m/s drive: the same items made and removed, in the same order and frames (' .. driveLog .. ' changes, hash '
  .. driveHash .. ')')
T.check(G.forestHash ~= nil and settledForests == G.settledForests and driveForests == G.driveForests
  and drivePosRot == G.drivePosRot and forestHash == G.forestHash, string.format('the settle and the drive: the same '
  .. 'Forests made and moved, in the same frames, as before (settled %d, after the drive %d, setPosRot %d, hash %d)',
  settledForests, driveForests, drivePosRot, forestHash))
T.check(nLog == idleLog, 'standing still: no Forest change in ' .. IDLE .. ' idle frames')
T.check(idleEngine == 0, 'standing still: no engine call in ' .. IDLE .. ' idle frames (' .. idleEngine .. ')')
T.check(skipped > 50 and skipKb < 2, string.format('standing still: a skipped pass makes no garbage (%d skipped: '
  .. '%.1f KB)', skipped, skipKb))
-- (the once-a-second recheck passes: RECHECK_S apart, a pass every EVERY_N = 3 frames at 1/55 s, so one every 19
-- passes (1.036 s); 300 frames are 100 passes: 5 or 6 by phase, 5 measured. Without the recheck: 0, and the garbage
-- checks pass more easily, Codex tq549 r1 P3)
T.check(rechecks >= 5 and rechecks <= 6, string.format('standing still: the once-a-second recheck passes still run '
  .. '(%d in %d idle frames)', rechecks, IDLE))
T.check(dkb < 12, string.format('standing still: little garbage in %d idle frames, %d recheck passes among them: '
  .. '%.1f KB', IDLE, rechecks, dkb))
T.done('trees_frame')
