-- luajit mod/tests/test_rebase_resend.lua
-- A rebase request unanswered for rebase.RESEND_S past the rebase distance is asked again (GitHub #1467), through
-- core.lua (swapcore_harness.lua): the answer to either is used, at most two are asked for at a time.
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
local S = dofile(dir .. '/stubs.lua')
local H = dofile(dir .. '/swapcore_harness.lua')(dir, T, S)
local rebase = require('beamngEarth/rebase')
local st, frames, received, last = H.core._state(), H.frames, H.received, H.last

local D = 2000
H.core.setRebaseDistance(D)
local anchorId = 1

local function put(x) H.veh.pos = vec3(x, 0, H.veh.pos.z); H.veh.vel = vec3(0, 0, 0) end
local function asked() return #received('prepare_anchor') end
local function committed() return #received('commit_anchor') end
local function late() st.pending.sentAt = st.clock - rebase.RESEND_S - 1 end
-- the car short of the distance, its request out, then past the distance
local function start(x)
  local n = asked()
  put(D - 250)
  T.check(H.pumpUntil(function() return asked() == n + 1 end, 20), 'a rebase is asked for before the distance')
  put(x or D + 10)
  frames(10)
  T.check(asked() == n + 1 and st.pending ~= nil, 'past the distance, not answered: it waits')
  return last('prepare_anchor')
end
local function ready(req)
  anchorId = anchorId + 1
  H.serverSend({ type = 'anchor_ready', requestId = req.requestId, anchorId = anchorId, lat = req.lat, lon = req.lon,
    groundZ = 0, terrain = H.block('hm_' .. anchorId .. '_0_0') })
  return anchorId
end
local function commits(id, what)      -- (the game not paused: the car is far past its block here, which the mod pauses for)
  T.check(H.pumpUntil(function()
    H.sim.paused = false
    local c = last('commit_anchor')
    return c ~= nil and c.anchorId == id and st.pending == nil and not st.rebasing
  end, 60), what)
end

-- the first answer comes late, the player having stopped: used (it was dropped once asked again)
do
  local first = start()
  T.check(first.prevId == nil, 'the first request names no other')
  late()
  for _ = 1, 20 do   -- heartbeats alone do not extend the wait
    H.serverSend({ type = 'anchor_progress', requestId = first.requestId, stage = 'terrain' })
    frames(1)
  end
  local again = last('prepare_anchor')
  T.check(again.requestId ~= first.requestId and again.prevId == first.requestId, 'asked again, naming the late one')
  local n = asked()
  late()
  frames(200)
  T.check(asked() == n, 'two at a time at most')
  local c = committed()
  local id = ready(first)
  commits(id, 'the late answer to the first request is used')
  ready(again)
  frames(60)
  T.check(committed() == c + 1, "the other's answer after the commit is left alone")
  T.check(st.pending == nil, 'nothing pending after it')
end

-- the re-send's answer comes first
do
  local first = start()
  late(); frames(5)
  local again = last('prepare_anchor')
  local id = ready(again)
  commits(id, "the re-send's answer is used")
  local c = committed()
  ready(first)
  frames(60)
  T.check(committed() == c, '... and the first one, later still, is not')
end

-- one of the two fails: the other is still waited for; then asked again after RETRY_S, not at once
do
  local first = start()
  late(); frames(5)
  local again, n = last('prepare_anchor'), asked()
  H.serverSend({ type = 'anchor_error', requestId = again.requestId, error = 'x' })
  frames(5)
  T.check(st.pending ~= nil and st.pending.requestId == first.requestId, 'the re-send failed: the first is still awaited')
  T.check(asked() == n, '... and nothing asked at once')
  T.check(H.pumpUntil(function() return asked() == n + 1 end, 20 * (rebase.RETRY_S + 2)), '... but after RETRY_S')
  T.check(last('prepare_anchor').prevId == first.requestId, '... naming the first')
  commits(ready(first), 'the first is used after all')
end

-- both fail: as one failed request (asked anew after RETRY_S)
do
  local first = start()
  late(); frames(5)
  local again, n = last('prepare_anchor'), asked()
  H.serverSend({ type = 'anchor_error', requestId = first.requestId, error = 'x' })
  H.serverSend({ type = 'anchor_error', requestId = again.requestId, error = 'x' })
  frames(5)
  T.check(st.pending == nil and asked() == n, 'both failed: nothing pending')
  T.check(H.pumpUntil(function() return asked() == n + 1 end, 20 * (rebase.RETRY_S + 2)), 'a new request after RETRY_S')
  T.check(last('prepare_anchor').prevId == nil, '... on its own')
  commits(ready(last('prepare_anchor')), '... and used')
end

-- the late answer no longer covers the player: the re-send is still waited for
do
  local first = start()
  late(); frames(5)
  local again, n = last('prepare_anchor'), asked()
  put(D + 3000)
  frames(3)
  local c = committed()
  ready(first)
  frames(20)
  T.check(committed() == c and st.pending ~= nil and st.pending.requestId == again.requestId and not st.pending.ready,
    'a stale late answer is dropped, the re-send still awaited')
  T.check(asked() == n, '... with nothing new asked')
  put(D + 10)
  commits(ready(again), '... and used')
end
T.done('test_rebase_resend')
