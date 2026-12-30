-- luajit mod/tests/test_core_robustness.lua  (docs/ROADMAP.md "Robustness: no server, lost server, lost internet")
-- Drives beamngEarth/core.lua against stubbed engine globals, a vehicle whose physics integrates its
-- velocity, a flat ground ray and a fake luasocket whose server can be down:
--   1. no server at level start: "starting", then "not running" with the start command; the car on
--      the flat start block is held at its edge (warned first), nothing is sent;
--   2. the server comes: hello (sessions: none yet), the "connected" line, the auto-teleport; while
--      the server is healthy the guard never acts, even at the block's edge;
--   3. the server dies: "connection lost - reconnecting (attempt n)", the car is held at the edge;
--   4. a restarted server (a new session whose anchor ids start at 1 again): hello names the old
--      session, the resync keeps the old session's tiles under their own key (anchor 1 of both
--      sessions apart), pose.held never names the old session's anchors, pose.sessions names the old
--      folder until its last tile object is deleted;
--   5. a server that does not answer terrain requests (unanswered for STUCK_S, or a terrain_error):
--      the guard holds the car, the banner says why; an answer and its commit end it;
--   6. the server's offline note in the banner and on the settings page; hidden in the pause menu;
--   7. an error inside the guard turns it off once (logged), never every frame.
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local S = dofile(dir .. '/stubs.lua')
-- (the v1.3.1 block, 1024² at 2 m: these checks are written for it; the 1 m default: test_lattice / test_follow)
require('beamngEarth/lattice').configure(1024, 2.0)
require('beamngEarth/follow').configure()
require('beamngEarth/rebase').configure(2048)
local framing = require('beamngEarth/framing')
local farfield = require('beamngEarth/farfield')
local banner = require('beamngEarth/banner')
local edgeguard = require('beamngEarth/edgeguard')
local calls = S.calls

local wire, wireN = {}, 0
function jsonEncode(msg) wireN = wireN + 1; wire['k' .. wireN] = msg; return 'k' .. wireN end
function jsonDecode(s) return wire[s] end

local errors = {}
log = function(level, tag, text) if level == 'E' then errors[#errors + 1] = tostring(text) end end

------------------------------------------------------------------------------------------
-- the vehicle: physics integrates the velocity every running frame

local DT = 0.05
local veh = { id = 1, pos = vec3(0, 0, 0.5), vel = vec3(0, 0, 0), sets = 0 }
function veh:getID() return self.id end
function veh:getPosition() return vec3(self.pos) end
function veh:getVelocity() return vec3(self.vel) end
function veh:getDirectionVector() return vec3(1, 0, 0) end
function veh:setClusterPosRelRot(node, x, y, z) self.pos = vec3(x, y, z) end
function veh:applyClusterVelocityScaleAdd(node, scale, ax, ay, az)
  self.sets = self.sets + 1
  self.vel = vec3(self.vel.x * scale + (ax or 0), self.vel.y * scale + (ay or 0), self.vel.z * scale + (az or 0))
end
function veh:setOriginalTransform() end
function veh:queueLuaCommand() end
function getPlayerVehicle() return veh end
function getAllVehicles() return { veh } end
spawn = { safeTeleport = function(v, pos) S.count('safeTeleport'); v.pos = vec3(pos.x, pos.y, 0.5); v.vel = vec3() end }
function quatFromDir() return quat(0, 0, 0, 1) end

-- the ground: z = 0 over the TerrainBlock's collidable area (whatever block is loaded), nothing elsewhere
local lattice = require('beamngEarth/lattice')
local groundBox = nil
function castRayStatic(from, d, len)
  local b = groundBox
  if not b or from.x < b[1] or from.x > b[3] or from.y < b[2] or from.y > b[4] or from.z < 0 then return len + 1 end
  return from.z <= len and from.z or len + 1
end
local function setGround(cx, cy) groundBox = { lattice.groundBox(cx, cy) } end

-- imgui: the banner is the text drawn near the top of the screen
local bannerTexts = {}
ui_imgui = setmetatable({
  Begin = function() return true end,
  BoolPtr = function(v) return { [0] = v } end,
  DoublePtr = function(v) return { [0] = v } end,
  FloatPtr = function(v) return { [0] = v } end,
  Button = function() return false end,
  GetMainViewport = function() return { Pos = { x = 0, y = 0 }, Size = { x = 1920, y = 1080 } } end,
  GetFontSize = function() return 16 end,
  CalcTextSize = function(t) return { x = #t * 8, y = 16 } end,
  ImVec2 = function(x, y) return { x = x, y = y } end,
  ImVec4 = function(r, g, b, a) return { r, g, b, a } end,
  GetColorU322 = function() return 0 end,
  GetBackgroundDrawList1 = function() return 'bg' end,
  ImDrawList_AddText1 = function(dl, pos, col, text) if pos.y < 100 then bannerTexts[#bannerTexts + 1] = text end end,
}, { __index = function() return function() end end })

------------------------------------------------------------------------------------------
-- fake luasocket: server.down refuses connections; failErr closes the open one

local server = { inbox = framing.newReassembler(), sent = {}, toClient = '', down = true, connects = 0 }
local function serverSend(msg) server.toClient = server.toClient .. framing.encode(jsonEncode(msg)) end
local function received(typ)
  local r = {}
  for _, m in ipairs(server.sent) do if m.type == typ then r[#r + 1] = m end end
  return r
end
local function last(typ) local r = received(typ); return r[#r] end
package.preload['socket'] = function()
  return { tcp = function()
    local c = {}
    function c:settimeout() end
    function c:connect()
      if server.down then return nil, 'connection refused' end
      server.connects = server.connects + 1
      return 1
    end
    function c:setoption() end
    function c:getpeername() return '127.0.0.1', 47613 end
    function c:close() end
    function c:send(data, i)
      server.inbox:feed(data:sub(i or 1))
      while true do
        local p = server.inbox:pop()
        if not p then break end
        server.sent[#server.sent + 1] = jsonDecode(p)
      end
      return #data
    end
    function c:receive()
      local chunk = server.toClient
      server.toClient = ''
      if server.failErr then
        local e = server.failErr
        server.failErr = nil
        return nil, e, chunk
      end
      return nil, 'timeout', chunk
    end
    return c
  end }
end

local core = require('beamngEarth/core')
require('beamngEarth/statusbar').enabled = false   -- its own test: test_statusbar.lua (these count text draws)
local wallNow = 0
core._governor().clock = function() return wallNow end
local st = core._state
-- the game's pause (simTimeAuthority): the edge guard and the drop hold pause the game; physics stands still then
simTimeAuthority = { paused = false }
function simTimeAuthority.pause(on) simTimeAuthority.paused = on and true or false end
function simTimeAuthority.getPause() return simTimeAuthority.paused end
local function frame(paused)
  paused = paused or simTimeAuthority.paused
  wallNow = wallNow + 16
  bannerTexts = {}
  core.onUpdate(DT, paused and 0 or DT)
  if not paused then veh.pos = veh.pos + vec3(veh.vel.x * DT, veh.vel.y * DT, 0) end
  core.onPreRender(DT, paused and 0 or DT)
end
local function frames(n) for _ = 1, n do frame() end end
local function pumpUntil(cond, max)
  for _ = 1, max or 400 do
    if cond() then return true end
    frame()
  end
  return cond()
end
local function shown() return bannerTexts[1] end
local function has(list, v) for _, x in ipairs(list or {}) do if x == v then return true end end return false end

------------------------------------------------------------------------------------------
-- 1. no server at level start

core.onExtensionLoaded() -- our level: the flat block, the world active
setGround(0, 0)
frames(3)
T.check(banner.current().id == 'starting' and shown() and shown():find('looking for the BeamNG.Earth server', 1, true),
  'just started: "looking for the BeamNG.Earth server"')
T.check(#server.sent == 0, 'no server: nothing sent')
frames(120) -- 6 s
T.check(core.banner().id == 'noserver' and shown():find('python3 server/earthd.py', 1, true),
  'no server after a few seconds: "not running" with the start command')
T.check(core.banner().text == shown(), 'the settings page line is the banner text')
T.check(calls.safeTeleport == 1, 'the car is on the flat start block')
-- drive east towards the flat block's edge (1024: [-1024, 1022])
veh.pos, veh.vel = vec3(600, 0, 0.5), vec3(20, 0, 0)
local warned, held = false, false
for _ = 1, 60 * 20 do
  frame()
  if st().guard.mode == 'warn' and shown():find('Near the edge', 1, true) then warned = true end
  if st().guard.mode == 'hold' and shown():find('Paused at the edge', 1, true) then held = true end
end
T.check(warned and held, 'no server: warned, then held at the edge (banner second line)')
T.check(veh.pos.x <= 1022 - edgeguard.STOP_M + 0.5 and simTimeAuthority.paused,
  string.format('the game paused with the car inside the flat block (x %.1f)', veh.pos.x))
T.check(#server.sent == 0, 'still nothing sent')

------------------------------------------------------------------------------------------
-- 2. the server comes

veh.pos, veh.vel = vec3(0, 0, 0.5), vec3(0, 0, 0) -- back from the flat block's edge (held there until an anchor commits)
server.down = false
T.check(pumpUntil(function() return #received('hello') == 1 end, 60), 'connected: hello sent')
local h = received('hello')[1]
T.check(type(h.sessions) == 'table' and #h.sessions == 0, 'hello.sessions: none yet (no server files in use)')
T.check(banner.current().id == 'starting', 'connected, waiting for the server\'s hello')
serverSend({ type = 'hello', overtureRelease = '2026-11-18.0', protocol = 4, format = 4, serverVersion = '0.4.0', sessionId = 's1', farFormat = 'cdae',
  material = 'bngEarthFar_v3', nearVisual = 'mesh' })
T.check(pumpUntil(function() return #received('prepare_anchor') == 1 end, 10), 'auto-teleport requested')
T.check(core.banner().id == 'recovered' and shown() == 'BeamNG.Earth server connected', 'the server came: "BeamNG.Earth server connected"')
local req = received('prepare_anchor')[1]
-- the start block fails once (#286: a damaged elevation download): the same teleport is asked again, not given up
serverSend({ type = 'anchor_error', requestId = req.requestId, error = 'DemUnavailable: undecodable tile' })
frames(20) -- 1 s
T.check(#received('prepare_anchor') == 1, 'a failed start block: not re-asked at once')
T.check(pumpUntil(function() return #received('prepare_anchor') == 2 end, 60 * 8), 'a failed start block is asked again')
local again = received('prepare_anchor')[2]
T.check(again.lat == req.lat and again.lon == req.lon and again.cx == req.cx and again.cy == req.cy,
  'the retry: the same place')
req = again
-- a healthy server, but the first anchor not built yet: terrain-follow cannot move the flat start
-- block at all (it follows anchors only), so the car on it is still held at its edge
veh.pos, veh.vel = vec3(950, 0, 0.5), vec3(20, 0, 0)
for _ = 1, 60 * 5 do frame() end
T.check(veh.pos.x <= 1022 - edgeguard.STOP_M + 0.5 and st().guard.mode == 'hold',
  string.format('server up, no anchor yet: held on the flat block (x %.1f, guard %s)', veh.pos.x, st().guard.mode))
veh.pos, veh.vel = vec3(0, 0, 0.5), vec3(0, 0, 0)
serverSend({ type = 'anchor_ready', requestId = req.requestId, anchorId = 1, lat = req.lat, lon = req.lon, groundZ = 0,
  terrain = { cx = 0, cy = 0, heightmap = '/temp/beamngEarth/s1/hm_1_0_0.png', size = 1024, squareSize = 2,
    zBase = 0, maxHeight = 1024, q = 1 / 64 } })
T.check(pumpUntil(function() return #received('commit_anchor') == 1 end, 10), 'teleport committed')
frames(5)
-- far tiles of session s1 (one with an imagery material)
local keys = {}
for i = 1, 4 do
  local k = '0_' .. i .. '_0'
  serverSend({ type = 'far_tile', anchorId = 1, key = k, level = 0, shape = '/temp/beamngEarth/s1/far_1_' .. k .. '.cdae',
    pos = { (i - 1) * 256 - 512, -128, 0 }, err = 0.1, state = 'group',
    material = i == 1 and 'bngEarthSat_1_0_1_0' or nil, texture = i == 1 and '/temp/beamngEarth/s1/far_1_0_1_0.dds' or nil,
    detail = i == 1 or nil })
  keys[i] = k
end
serverSend({ type = 'far_swap', anchorId = 1, id = 1, add = keys, remove = {}, dIn = 0, dOut = 0 })
serverSend({ type = 'far_done', anchorId = 1, count = 4 })
T.check(pumpUntil(function() return farfield.stats().live == 4 end, 100), 's1 tiles shown')
local nPose = #received('pose')
T.check(pumpUntil(function() return #received('pose') > nPose end, 30), 'poses')
T.check(has(last('pose').sessions, 's1') and #last('pose').sessions == 1, 'pose.sessions: the s1 folder')
T.check(farfield.session() == 's1', 'the far field knows its session')
for _ = 1, 100 do frame() end
T.check(core.banner().id == 'ok' and not shown(), 'all is well: the banner is hidden')
-- healthy: the guard never acts, even driving at the edge (terrain-follow's job)
veh.pos, veh.vel = vec3(990, 0, 0.5), vec3(20, 0, 0)
local sets = veh.sets
frames(10)
T.check(st().guard.mode ~= 'hold' and not st().guard.pausedByUs and veh.sets == sets and veh.vel.x == 20,
  'healthy server: no pause short of the edge, no call (the block follows)')
veh.pos, veh.vel = vec3(0, 0, 0.5), vec3(0, 0, 0)
-- answer the terrain request that drive caused, so the server is healthy again
local pt = last('prepare_terrain')
serverSend({ type = 'terrain_ready', requestId = pt.requestId, anchorId = 1, cx = pt.cx, cy = pt.cy,
  heightmap = '/temp/beamngEarth/s1/hm_1_x.png', size = 1024, squareSize = 2, zBase = 0, maxHeight = 1024, q = 1 / 64 })
frames(5)
T.check(st().terrainPending == nil or st().terrainPending.ready, 'terrain answered')

------------------------------------------------------------------------------------------
-- 3. the server dies

server.failErr, server.down = 'closed', true
frames(2)
T.check(not st().sessionId and core.banner().id == 'lost' and shown():find('reconnecting (attempt', 1, true),
  'connection lost: "reconnecting (attempt n)"')
frames(130) -- 6.5 s: a retry every 2 s
T.check(shown():find('(attempt 3)', 1, true) ~= nil, 'the attempt number counts up: ' .. tostring(shown()))
setGround(0, 0)
local b = st().block
veh.pos, veh.vel = vec3(b.cx + 400, b.cy, 0.5), vec3(25, 0, 0)
local nSent = #server.sent
for _ = 1, 60 * 20 do frame() end
local x1 = select(3, lattice.groundBox(b.cx, b.cy))
T.check(veh.pos.x <= x1 - edgeguard.STOP_M + 0.5 and simTimeAuthority.paused and st().guard.mode == 'hold',
  string.format('server gone: paused with the car %.1f m inside the edge', x1 - veh.pos.x))
T.check(shown():find('Paused at the edge', 1, true) and shown():find('Lost the BeamNG.Earth server', 1, true), 'banner: lost + held')
T.check(#server.sent == nSent, 'nothing sent while disconnected')

------------------------------------------------------------------------------------------
-- 4. a restarted server: a new session, anchor ids from 1 again

server.down = false
T.check(pumpUntil(function() return #received('hello') == 2 end, 60), 'reconnected: hello')
T.check(has(last('hello').sessions, 's1'), 'hello.sessions names the old session (its tiles are on screen)')
local nA = #received('prepare_anchor')
serverSend({ type = 'hello', overtureRelease = '2026-11-18.0', protocol = 4, format = 4, serverVersion = '0.4.0', sessionId = 's2', farFormat = 'cdae',
  material = 'bngEarthFar_v3', nearVisual = 'mesh', restartable = true,     -- (6b: the settings page's restart)
  startSettings = { groundGrid = '1', expAiTunnels = false, serverCores = 'auto' } })
T.check(pumpUntil(function() return #received('prepare_anchor') == nA + 1 end, 10), 'resync requested')
local rs = last('prepare_anchor')
T.check(rs.lat == req.lat and rs.lon == req.lon, 'resync at the same origin')
-- Until the resync commits, our anchor id is s1's: s2 numbers its own anchors from 1 too (its resync
-- anchor is 1), so a pose / prepare_terrain / commit_terrain naming anchor 1 would make s2 switch to
-- its anchor 1 and stream tiles the far field files under s1. Nothing names it, and the block cannot
-- follow meanwhile: the guard keeps holding the car (it was at rest at the wall; now it pushes on).
nPose = #received('pose')
local nPt0, nCt0 = #received('prepare_terrain'), #received('commit_terrain')
veh.vel = vec3(25, 0, 0)
for _ = 1, 60 * 4 do frame() end
T.check(#received('pose') == nPose and #received('prepare_terrain') == nPt0 and #received('commit_terrain') == nCt0,
  string.format('before the resync commits: no pose / prepare_terrain / commit_terrain with an s1 anchor id (%d %d %d)',
    #received('pose') - nPose, #received('prepare_terrain') - nPt0, #received('commit_terrain') - nCt0))
T.check(st().guard.mode == 'hold' and veh.pos.x <= x1 - edgeguard.STOP_M + 0.5,
  string.format('the server is back but the block cannot follow until the resync commits: still held (x %.1f, %s)',
    veh.pos.x, st().guard.mode))
-- the restarted server cannot build the resync's terrain (offline, never visited): asked again
serverSend({ type = 'anchor_error', requestId = rs.requestId, error = 'DemUnavailable' })
T.check(pumpUntil(function() return #received('prepare_anchor') == nA + 2 end, 60 * 8), 'a failed resync is asked again')
rs = last('prepare_anchor')
T.check(rs.lat == req.lat and rs.lon == req.lon, 'the retry: the same origin')
T.check(st().guard.mode == 'hold' and veh.pos.x <= x1 - edgeguard.STOP_M + 0.5, 'still held while the resync fails')
-- the resync is ready while the guard holds the car at the hard edge, still heading out at 25 m/s (the pause keeps its
-- velocity): the commit needs physics running, so the hold gives way to it; the guard must not pause again before the
-- commit (Codex stallfix #12: let go, paused again by the edge rule the next frame, the commit declined while paused,
-- and so on)
do
  local pause0, lets, holds = simTimeAuthority.pause, 0, 0
  simTimeAuthority.pause = function(on)
    if simTimeAuthority.paused and not on then lets = lets + 1 end
    if not simTimeAuthority.paused and on then holds = holds + 1 end
    pause0(on)
  end
  -- (streaming busy: the governor gives no non-urgent heavy slot for the first second)
  local gov = core._governor()
  local rh0, denied = gov.requestHeavy, 0
  gov.requestHeavy = function(self, urgent)
    if not urgent and denied < 20 then denied = denied + 1; return false end
    return rh0(self, urgent)
  end
  local nC4 = #received('commit_anchor')
  serverSend({ type = 'anchor_ready', requestId = rs.requestId, anchorId = 1, lat = rs.lat, lon = rs.lon, groundZ = 0,
    terrain = { cx = rs.cx, cy = rs.cy, heightmap = '/temp/beamngEarth/s2/hm_1_r.png', size = 1024, squareSize = 2,
      zBase = 0, maxHeight = 1024, q = 1 / 64 } })
  local okC = pumpUntil(function() return #received('commit_anchor') > nC4 end, 20)
  simTimeAuthority.pause, gov.requestHeavy = pause0, rh0
  T.check(okC and last('commit_anchor').anchorId == 1, 'resync committed (anchor 1 of s2) with the car held heading out')
  T.check(lets == 1 and holds == 0, string.format('... the hold let go once for it, never paused again before it (%d %d)',
    lets, holds))
  T.check(veh.pos.x <= x1 + 1, string.format('... the car moved at most a frame or two meanwhile (x %.1f)', veh.pos.x))
end
veh.vel = vec3(0, 0, 0)
setGround(rs.cx, rs.cy)
T.check(farfield.session() == 's2', 'the far field is in session s2')
T.check(farfield._old(1, keys[2], 's1') ~= nil and farfield._old(1, keys[2], 's2') == nil and farfield.stats().old == 4,
  's1 tiles kept as old tiles under their own session (anchor 1 of s1, not of s2)')
T.check(#farfield.heldAnchors() == 0, 'heldAnchors: never s1\'s numbers')
nPose = #received('pose')
T.check(pumpUntil(function() return #received('pose') > nPose end, 30), 'poses after the resync')
T.check(has(last('pose').sessions, 's1') and #last('pose').held == 0, 'pose.sessions still names s1 while its tiles are shown')
T.check(st().guard.mode ~= 'hold' and not st().guard.pausedByUs, 'healthy again: the guard holds nothing')
-- s2 covers the area and says far_done: the s1 tiles go, then the folder is released
local keys2 = {}
for i = 1, 4 do
  local k = '0_' .. i .. '_0'
  serverSend({ type = 'far_tile', anchorId = 1, key = k, level = 0, shape = '/temp/beamngEarth/s2/far_1_' .. k .. '.cdae',
    pos = { (i - 1) * 256 - 512, -128, 0 }, err = 0.1, state = 'group' })
  keys2[i] = k
end
serverSend({ type = 'far_swap', anchorId = 1, id = 1, add = keys2, remove = {}, dIn = 0, dOut = 0 })
serverSend({ type = 'far_done', anchorId = 1, count = 4 })
T.check(pumpUntil(function() return farfield.stats().old == 0 and farfield.stats().deleting == 0 end, 200),
  's1 tiles gone once s2 covers them')
T.check(pumpUntil(function() return not has(farfield.heldSessions(), 's1') end, 400), 'the s1 material deleted too')
nPose = #received('pose')
T.check(pumpUntil(function() return #received('pose') > nPose end, 30), 'a pose')
T.check(not has(last('pose').sessions, 's1') and has(last('pose').sessions, 's2'), 'pose.sessions: s1 released, s2 in use')

------------------------------------------------------------------------------------------
-- 5. a server that does not answer terrain requests

b = st().block
local _, _, ex1 = lattice.groundBox(b.cx, b.cy)
veh.pos, veh.vel = vec3(b.cx + 300, b.cy, 0.5), vec3(20, 0, 0)
local nPt = #received('prepare_terrain')
T.check(pumpUntil(function() return #received('prepare_terrain') > nPt end, 40), 'terrain-follow asks')
frames(20)
T.check(st().guard.mode == 'off', 'just asked: the guard waits (the server may be slow)')
T.check(core.autodriveReady(), 'pending optional terrain alone does not stop Autodrive well inside loaded ground')
T.check(pumpUntil(function() return st().guard.mode == 'warn' end, 60 * 20), 'late terrain reaches the loaded-edge warning')
T.check(not core.autodriveReady(), 'Autodrive brakes at the late-ground warning before the common guard pauses')
for _ = 1, 60 * 20 do frame() end
T.check(veh.pos.x <= ex1 - edgeguard.STOP_M + 0.5 and simTimeAuthority.paused,
  string.format('unanswered for STUCK_S: paused %.1f m inside the edge', ex1 - veh.pos.x))
-- (connected and no terrain_error: "still building" until nothing at all came from it for TERRAIN_SILENT_S, tq187)
T.check(shown() ~= nil and shown():find('Next ground is still building', 1, true) == 1,
  'a minute late, the server connected: the building line (' .. tostring(shown()) .. ')')
T.check(pumpUntil(function()
  return shown() == 'Paused at the edge of the loaded ground until the BeamNG.Earth server answers terrain requests again (resume to drive back)'
end, core.TERRAIN_SILENT_S * 20), 'banner: the server does not answer terrain requests')
T.check(not core.autodriveReady(), 'a guard-owned pause never permits Autodrive recovery toward the edge')
pt = last('prepare_terrain')
serverSend({ type = 'terrain_ready', requestId = pt.requestId, anchorId = 1, cx = pt.cx, cy = pt.cy,
  heightmap = '/temp/beamngEarth/s2/hm_1_f.png', size = 1024, squareSize = 2, zBase = 0, maxHeight = 1024, q = 1 / 64 })
T.check(pumpUntil(function() return st().block.cx == pt.cx end, 100), 'the answer arrives and commits once the car is past the commit distance')
setGround(pt.cx, pt.cy)
frames(2)
T.check(st().guard.mode ~= 'hold' and not st().guard.pausedByUs and not shown(), 'answered: the guard holds nothing, the banner hidden')
T.check(core.autodriveReady(), 'committed terrain releases the Autodrive warning hold')
do
  local g = st().guard
  local mode, healthy = g.mode, g.healthy
  g.mode, g.healthy = 'warn', true
  T.check(core.autodriveReady(), 'a healthy following block does not create unnecessary warning braking')
  g.mode, g.healthy = mode, healthy
end
-- a terrain_error: held for ERROR_HOLD_S
veh.vel = vec3(0, 0, 0)
b = st().block
veh.pos = vec3(b.cx + 400, b.cy, 0.5)
T.check(pumpUntil(function() return st().terrainPending ~= nil end, 40), 'asks again')
serverSend({ type = 'terrain_error', requestId = st().terrainPending.requestId, anchorId = 1, error = 'no elevation data' })
frames(3)
T.check(st().guard.mode ~= 'off', 'terrain_error: the guard runs')

------------------------------------------------------------------------------------------
-- 6. the server's offline note; the pause menu

veh.pos = vec3(b.cx, b.cy, 0.5)
serverSend({ type = 'status', text = 'Far field ready | Offline - using cached data', backlog = 0 })
frames(2)
T.check(core.banner().id == 'offline' and shown():find('internet data sources unreachable', 1, true), 'offline: in the banner')
local settings = require('beamngEarth/settings')
beamngEarth_core = core
local ui = settings.uiState()
T.check(ui.status.banner and ui.status.banner.id == 'offline' and ui.status.banner.level == 'warn'
  and ui.status.banner.text:find('internet data sources', 1, true), 'the settings page gets the same state line')
beamngEarth_core = nil
core.onUiChangedState('menu', 'play')
frames(2)
T.check(not shown(), 'pause menu: the banner is hidden')
core.onUiChangedState('play', 'menu')
frames(1)
T.check(shown() ~= nil, 'back in play: shown')
serverSend({ type = 'status', text = 'Far field ready', backlog = 0 })
frames(2)
T.check(core.banner().id ~= 'offline', 'the note gone: the offline line goes')

------------------------------------------------------------------------------------------
-- 6b. the settings page's "Restart world server" (srvrestart.lua): the button offered for a setting read only at the
-- server's start, the request, the car held from the server's yes while it is gone and comes back as a new session,
-- let go for the resync's commit, released once the world is back; the banner says "Restarting", never "Lost"

do
  local sr = require('beamngEarth/srvrestart')
  local order = { 'groundGrid', 'expAiTunnels', 'serverCores' }
  local mine = { groundGrid = '1', expAiTunnels = true, serverCores = 'auto' }
  local rs0 = core.restartState(mine, order)
  T.check(rs0.restartable == true and #rs0.pending == 1 and rs0.pending[1] == 'expAiTunnels' and not rs0.busy,
    'a switch changed since the server started: pending, and the server can restart')
  T.check(#core.restartState({ groundGrid = '1', expAiTunnels = false }, order).pending == 0, 'as started: nothing pending')
  veh.pos, veh.vel = vec3(b.cx, b.cy, 0.5), vec3(0, 0, 0)
  simTimeAuthority.paused = false       -- (the player resumed the game section 5's terrain error paused)
  frames(5)
  -- (the road tiles round the car: the test says when they are in)
  local roadsM = require('beamngEarth/roads')
  local readyAround0 = roadsM.readyAround
  local roadsReady = false
  roadsM.readyAround = function() return roadsReady end
  local nHello, nA6 = #received('hello'), #received('prepare_anchor')
  -- the key the server wrote in the game's folder (server srvrestart.write_key): without it nothing is sent
  local keyFile = nil
  local readFile0 = rawget(_G, 'readFile')
  readFile = function(p) return p == core.RESTART_KEY_FILE and keyFile or nil end
  local okK, whyK = core.restartServer()
  T.check(okK == false and whyK:find('restart key', 1, true) and last('server_restart') == nil,
    'no key in the game\'s folder: refused here, nothing sent')
  keyFile = '0123456789abcdef0123456789abcdef\n'
  T.check(core.restartServer() == true and last('server_restart') ~= nil, 'the button sends server_restart')
  T.check(last('server_restart').key == '0123456789abcdef0123456789abcdef', '... with the key')
  T.check(select(2, core.restartServer()) == 'a restart is under way', 'once: a second press is refused')
  frames(2)
  T.check(not simTimeAuthority.paused, 'asked: the car not held before the server says yes')
  serverSend({ type = 'server_restart', ok = true })
  frames(2)
  T.check(core._restart.phase == 'stopping' and simTimeAuthority.paused and core._restart.ours,
    'the server said yes: the car held (the game paused)')
  T.check(shown() and shown():find('Restarting the world server', 1, true), 'banner: restarting: ' .. tostring(shown()))
  server.failErr, server.down = 'closed', true
  frames(3)
  T.check(core._restart.phase == 'starting' and simTimeAuthority.paused, 'the server gone: waiting for it, still held')
  T.check(shown():find('Restarting the world server', 1, true) and not shown():find('Lost the BeamNG.Earth server', 1, true),
    'banner: restarting, not "lost": ' .. tostring(shown()))
  local ui6 = (function() beamngEarth_core = core; local u = settings.uiState(); beamngEarth_core = nil; return u end)()
  T.check(ui6.status.restart and ui6.status.restart.busy == true and ui6.status.restart.restartable == false,
    'the settings page: busy, no button while it is gone')
  frames(60)
  server.down = false
  T.check(pumpUntil(function() return #received('hello') == nHello + 1 end, 80), 'reconnected after the restart: hello')
  serverSend({ type = 'hello', overtureRelease = '2026-11-18.0', protocol = 4, format = 4, serverVersion = '0.4.0', sessionId = 's3', farFormat = 'cdae',
    material = 'bngEarthFar_v3', nearVisual = 'mesh', restartable = true,
    season = 'auto', startSettings = { groundGrid = '1', expAiTunnels = true, serverCores = 'auto', seasonDate = '07-01' } })
  T.check(pumpUntil(function() return #received('prepare_anchor') == nA6 + 1 end, 10), 'the new server: resync requested')
  T.check(require('beamngEarth/seasonlook').date().yday == 182 and not require('beamngEarth/trees').groupOff.straw_n,
    'the new server date applies to leaves and seasonal groups before the first tile')
  T.check(core.restartState({ seasonDate = 'real' }, settings.ORDER).pending[1] == 'seasonDate',
    'switching back to real time needs a restart')
  T.check(core._restart.phase == 'loading' and simTimeAuthority.paused, 'the new session: still held while the world loads')
  local rs6 = last('prepare_anchor')
  serverSend({ type = 'anchor_ready', requestId = rs6.requestId, anchorId = 1, lat = rs6.lat, lon = rs6.lon, groundZ = 0,
    terrain = { cx = rs6.cx, cy = rs6.cy, heightmap = '/temp/beamngEarth/s3/hm_1_r.png', size = 1024, squareSize = 2,
      zBase = 0, maxHeight = 1024, q = 1 / 64 } })
  local nC = #received('commit_anchor')
  T.check(pumpUntil(function() return #received('commit_anchor') == nC + 1 end, 40),
    'the resync commits (the hold let go for it: vehicles move only with physics running)')
  frames(3)
  T.check(core._restart.phase == 'loading' and simTimeAuthority.paused and core._restart.ours,
    'committed, the road tiles round the car not in yet: held again')
  roadsReady = true
  T.check(pumpUntil(function() return core._restart.phase == 'done' end, 40) and not simTimeAuthority.paused
    and not core._restart.ours, 'the world back: done, the car let go')
  frames(1)
  T.check(shown() == sr.TEXT.done, 'banner: restarted: ' .. tostring(shown()))
  T.check(#core.restartState(mine, order).pending == 0, 'the new server started with the switch: nothing pending')
  T.check(pumpUntil(function() return core._restart.phase == nil end, 60 * 10), 'the line goes after a few seconds')
  setGround(rs6.cx, rs6.cy)
  -- a refusal (an older or hand-started server): said, the car never held
  serverSend({ type = 'hello', overtureRelease = '2026-11-18.0', protocol = 4, format = 4, serverVersion = '0.4.0', sessionId = 's3', farFormat = 'cdae',
    material = 'bngEarthFar_v3', nearVisual = 'mesh' })
  frames(3)
  local okR, whyR = core.restartServer()
  T.check(okR == false and whyR:find('not started by the BeamNG.Earth app', 1, true), 'a server without a supervisor: no restart')
  T.check(core.restartState(mine, order).restartable == false, '... and no button')
  -- A server without a supervisor can also report a profile mismatch. Its instructions take priority.
  local original, notice = rawget(_G, 'guihooks'), nil
  guihooks = { trigger = function(event, data)
    if event == 'Message' and data.category == 'bngEarthUserDir' then notice = data.msg end
  end }
  local profile = '/games/BeamNG drive/current'
  local function mismatch(saved)
    notice = nil
    serverSend({ type = 'user_dir_mismatch', server = '/elsewhere', game = profile, saved = saved })
    frames(3)
    return core.restartState(mine, order)
  end
  local count = #received('server_restart')
  local panel = mismatch(false)
  local allowed, reason = core.restartServer()
  T.check(notice and notice:find('--user-dir', 1, true) and notice:find(profile, 1, true)
    and not notice:find("it will use", 1, true), 'unsaved folder: show the profile and the required launcher argument')
  T.check(not panel.restartable and panel.relaunch == notice and not allowed and reason == notice,
    'unsaved folder: the restart panel and refusal give the same instruction')
  local function checkAutomatic(saved)
    panel = mismatch(saved)
    T.check(panel.relaunch == core.RELAUNCH_TEXT and notice and notice:find("it will use", 1, true)
      and not notice:find('--user-dir', 1, true), 'saved or legacy folder: retain the automatic correction notice')
  end
  checkAutomatic(true)
  checkAutomatic(nil)
  T.check(#received('server_restart') == count, 'folder mismatch: no restart sent')
  guihooks = original
  roadsM.readyAround = readyAround0
  readFile = readFile0
end

------------------------------------------------------------------------------------------
-- 6c. the map data's release of the level's world (releasepin.lua; server overturepick.py: the app's supervisor picks
-- it once a session). Codex's scenarios on the earlier design: a level loaded while no server is connected is pinned
-- by the next server's hello, never by the gone one's; a server of another release, or one too old to say after a
-- known one, streams nothing into the level (no anchor, no resync, no teleport) and nothing restarts by itself; the
-- level's release back: the resync goes on

do
  local A, B = '2026-11-18.0', '2099-01-16.0'
  local roadsM = require('beamngEarth/roads')
  local readyAround0 = roadsM.readyAround
  roadsM.readyAround = function() return true end
  local function reconnect(hello)
    local n = #received('hello')
    server.failErr, server.down = 'closed', true
    frames(3)
    server.down = false
    T.check(pumpUntil(function() return #received('hello') == n + 1 end, 80), '6c: reconnected: hello')
    serverSend(hello)
    frames(10)
  end
  local function hello(sid, rel)
    return { type = 'hello', protocol = 4, format = 4, serverVersion = '0.4.0', sessionId = sid, farFormat = 'cdae',
      material = 'bngEarthFar_v3', nearVisual = 'mesh', restartable = true, overtureRelease = rel }
  end
  local nR = #received('server_restart')
  -- (the level so far: servers of A)
  T.check(core._relpin.pinned(core._relpinState) == A, '6c: pinned to the level\'s servers\' release')
  T.check(core.mapDataDate() == A:sub(1, 10), '6c: its day for the maps: ' .. tostring(core.mapDataDate()))
  local nA = #received('prepare_anchor')
  reconnect(hello('r1', B))
  T.check(#received('prepare_anchor') == nA and st().releaseHold == true and st().resync == true,
    '6c: a server of another release: held, no resync')
  local sA = st().anchor
  core.teleport(sA.lat + 0.01, sA.lon)
  frames(3)
  T.check(#received('prepare_anchor') == nA, '6c: a teleport while held: nothing asked')
  T.check(#received('server_restart') == nR, '6c: nothing restarts by itself')
  -- the level loaded again while no server is connected (Codex high 1): the next server's release is the level's
  server.failErr, server.down = 'closed', true
  frames(3)
  core.onClientEndMission()
  core.onClientStartMission()
  T.check(core._relpin.pinned(core._relpinState) == nil, '6c: a level started while disconnected: not pinned yet')
  T.check(core.mapDataDate() == nil, '6c: ... and no day for the maps')
  local n = #received('hello')
  server.down = false
  T.check(pumpUntil(function() return #received('hello') == n + 1 end, 80), '6c: the new server: hello')
  serverSend(hello('r2', B))
  T.check(pumpUntil(function() return #received('prepare_anchor') == nA + 1 end, 20),
    '6c: the fresh level is pinned by the live server\'s hello: its start teleport asked')
  T.check(st().releaseHold == nil and core._relpin.pinned(core._relpinState) == B, '6c: pinned to the new release')
  local rq = last('prepare_anchor')
  serverSend({ type = 'anchor_ready', requestId = rq.requestId, anchorId = 1, lat = rq.lat, lon = rq.lon, groundZ = 0,
    terrain = { cx = rq.cx, cy = rq.cy, heightmap = '/temp/beamngEarth/r2/hm_1_0_0.png', size = 1024, squareSize = 2,
      zBase = 0, maxHeight = 1024, q = 1 / 64 } })
  local nC = #received('commit_anchor')
  T.check(pumpUntil(function() return #received('commit_anchor') == nC + 1 end, 40), '6c: the start commits')
  setGround(rq.cx, rq.cy)
  frames(5)
  -- a server too old to say its release after a known pin (Codex high 2): held
  nA = #received('prepare_anchor')
  reconnect(hello('r3', nil))
  T.check(#received('prepare_anchor') == nA and st().releaseHold == true, '6c: an older server after a known pin: held')
  for _ = 1, 60 * 3 do frame() end
  T.check(#received('prepare_anchor') == nA, '6c: held: the resync retry asks nothing')
  -- another release: held as well
  reconnect(hello('r4', A))
  T.check(#received('prepare_anchor') == nA and st().releaseHold == true, '6c: another release: held')
  -- the level's release back: the resync goes on
  reconnect(hello('r5', B))
  T.check(#received('prepare_anchor') == nA + 1 and st().releaseHold == nil, '6c: the level\'s release back: resync')
  local rs = last('prepare_anchor')
  serverSend({ type = 'anchor_ready', requestId = rs.requestId, anchorId = 1, lat = rs.lat, lon = rs.lon, groundZ = 0,
    terrain = { cx = rs.cx, cy = rs.cy, heightmap = '/temp/beamngEarth/r5/hm_1_r.png', size = 1024, squareSize = 2,
      zBase = 0, maxHeight = 1024, q = 1 / 64 } })
  nC = #received('commit_anchor')
  T.check(pumpUntil(function() return #received('commit_anchor') == nC + 1 end, 40), '6c: the resync commits')
  T.check(#received('server_restart') == nR, '6c: no restart asked by itself in all of it')
  setGround(rs.cx, rs.cy)
  roadsM.readyAround = readyAround0
end

-- the 3D map far away (a view frame): st.player is the view's target then, the maps' list and the GPS ask for the car
do
  T.check(core.carPlace() == nil, 'no view frame: no place of its own')
  local a = st().anchor
  local p = getPlayerVehicle(0):getPosition()
  local lat, lon = a:worldToGeodetic(p.x, p.y, p.z)
  local hidden = core._setViewHidden          -- (the vehicles and the ground: the game's)
  core._setViewHidden = function() end
  core._enterViewFrame({ apply = function(_, x, y, z) return x + 5000, y, z end })
  local c = core.carPlace()
  T.check(c and math.abs(c.lat - lat) < 1e-9 and math.abs(c.lon - lon) < 1e-9, 'in a view frame: where the car stands')
  core._leaveViewFrame()
  T.check(core.carPlace() == nil, 'and none again after it')
  -- the GPS goes on with the car: a view flown to a step of the route, or to its end, neither moves it on nor arrives
  local G, geodesy = require('beamngEarth/gps'), require('beamngEarth/geodesy')
  local clock0, t, rq, tk, cam, map3d, coreG = os.clock, 1e6, core.requestRoute, core.takeRoute, core_camera, beamngEarth_map3d, beamngEarth_core
  os.clock = function() t = t + 0.02 return t end
  beamngEarth_core = core
  local asked, ans, m, pts = {}, nil, 111194.93, {}
  for i = 0, 200 do pts[#pts + 1] = { lat + i * 0.1, lon } end          -- 20 degrees north
  core.requestRoute = function(_, la) asked[#asked + 1] = la ans = { points = pts, dist = 20 * m, dur = 20 * m / 30 } return true end
  core.takeRoute = function() local r = ans ans = nil return r end
  local function left() frames(40) local s = G.status() return s and s.remaining and s.remaining / 1000 or -1 end
  local function look(la)
    core._enterViewFrame({ apply = function(_, x, y, z) return x, y, z end })
    st().anchor = geodesy.newAnchor(la, lon)
    beamngEarth_map3d = { CAMERA = 'e', isActive = function() return true end, state = function() return { lat = la, lon = lon } end }
    core_camera = setmetatable({ getPositionXYZ = function() return 0, -1000, 1500 end, getForwardXYZ = function() return 0, 0.5, -0.8 end,
      getFovDeg = function() return 55 end, getGlobalCameras = function() return { e = { target = { x = 0, y = 0, z = 0 } } } end }, { __index = cam or {} })
  end
  local function back()
    core._leaveViewFrame()
    st().anchor, beamngEarth_map3d, core_camera = a, map3d, cam
  end
  G.setDestination(lat + 20, lon, 'Far')
  local d0 = left()
  T.check(d0 > 2200 and d0 < 2250, 'a route of 2,224 km: ' .. d0)
  look(lat + 12)
  local d1 = left()
  T.check(math.abs(d1 - d0) < 1, 'the view on a step on the way: the distance left is the car\'s: ' .. d1)
  back()
  look(lat + 20)
  T.check(math.abs(left() - d0) < 1, 'the view on the destination: not arrived')
  G.setDestination(lat + 20.001, lon, 'Far')
  left()
  T.check(math.abs(asked[#asked] - lat) < 0.01, 'a route asked meanwhile: from the car: ' .. asked[#asked])
  back()
  T.check(math.abs(left() - d0) < 1, 'back at the car: the route is still there')
  G.clear()
  core.requestRoute, core.takeRoute, os.clock, beamngEarth_core = rq, tk, clock0, coreG
  core._setViewHidden = hidden
end

------------------------------------------------------------------------------------------
-- 7. an error inside the guard: off once, logged, never thrown

server.failErr, server.down = 'closed', true
frames(2)
veh.pos, veh.vel = vec3(b.cx + 900, b.cy, 0.5), vec3(10, 0, 0)
castRayStatic = function() error('ray broke') end
errors = {}
local ok = pcall(frames, 20)
T.check(ok and st().guard.mode == 'off' and #errors == 1 and errors[1]:find('edge guard turned off', 1, true),
  'a guard error: turned off once, logged once, nothing raised')

core.onExtensionUnloaded()
-- "Put on the rails": not where something else is about to place the car, and a word on why it does nothing
do
  local roads, settings = require('beamngEarth/roads'), require('beamngEarth/settings')
  local get, put, said, asked, on = settings.get, roads.putOnRails, nil, 0, false
  settings.get = function(k) if k == 'expRailCollide' then return on end return get(k) end
  roads.putOnRails = function() asked = asked + 1 return 'placed', 1.435, {} end
  local message = ui_message
  ui_message = function(t) said = t end
  local s = core._state
  s = type(s) == 'function' and s() or s
  local keep = { s.inOurLevel, s.viewFrame, s.rebasing, s.placeFrames, s.startSettings }
  s.inOurLevel, s.viewFrame, s.rebasing, s.placeFrames, s.startSettings = true, nil, nil, nil, nil
  local hold = core.dropHoldState()
  local active = hold.active
  hold.active = false
  roads.railplace.clear()
  T.check(core.putOnRails() == 'off' and said:find('Solid railway rails', 1, true) and asked == 0, 'rails: the setting is off')
  on, s.startSettings = true, { expRailCollide = false }
  T.check(core.putOnRails() == 'restart' and asked == 0, 'rails: on, but the server started without')
  on = false
  roads.railplace.add('k', {}, { tracks = { { g = 1.435, l = { 0, 0, 0, 9, 0, 0 } } } })
  local floor, till = s.floorZ, s.floorWait
  local wait, lifted = s.deckWait, s.deckLifted
  s.floorZ, s.floorWait, s.deckWait = -8, core.waitStart(), core.waitStart()
  T.check(core.putOnRails() == 'placed' and asked == 1, 'rails: sent by a server that has them on by itself')
  T.check(s.floorZ == nil and s.floorWait == nil and s.deckWait == nil and s.deckLifted, 'rails: not taken into a tunnel or onto a bridge afterwards')
  s.floorZ, s.floorWait, s.deckWait, s.deckLifted = floor, till, wait, lifted
  hold.active = true
  T.check(core.putOnRails() == 'loading' and asked == 1, 'rails: not during a drop hold')
  hold.active, s.viewFrame = false, {}
  T.check(core.putOnRails() == nil and asked == 1, 'rails: not from the 3D map\'s view')
  s.viewFrame, s.rebasing = nil, {}
  T.check(core.putOnRails() == 'loading' and asked == 1, 'rails: not in a rebase')
  s.inOurLevel, s.viewFrame, s.rebasing, s.placeFrames, s.startSettings = keep[1], keep[2], keep[3], keep[4], keep[5]
  hold.active = active
  roads.railplace.clear()
  settings.get, roads.putOnRails, ui_message = get, put, message
end
T.done('test_core_robustness')
