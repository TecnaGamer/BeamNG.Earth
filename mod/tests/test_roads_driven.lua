-- luajit mod/tests/test_roads_driven.lua (roads_driven.lua: ring buffer, atomic save, short teleports)
local dir = (arg[0]:match('^(.*)[/\\]') or '.')
local T = dofile(dir .. '/testlib.lua')
dofile(dir .. '/stubs.lua')

-- Mock file I/O + BeamNG FS + log
local files = {}
local savedPretty = nil
local writeCount = 0
local renameCount = 0
local failWrite = false
local failRename = false
local logs = {}

function log(level, tag, msg)
  logs[#logs + 1] = { level = level, tag = tag, msg = msg }
end

function jsonReadFile(path)
  return files[path]
end

function jsonWriteFile(path, data, pretty)
  writeCount = writeCount + 1
  if failWrite then
    return false
  end
  savedPretty = pretty
  files[path] = data
  return true
end

FS = {
  fileExists = function(_, p) return files[p] ~= nil end,
  renameFile = function(_, src, dst)
    renameCount = renameCount + 1
    if failRename then return -1 end
    if files[src] == nil then return -2 end
    files[dst] = files[src]
    files[src] = nil
    return 0
  end,
  removeFile = function(_, p)
    files[p] = nil
    return 0
  end,
}

-- Mock active driving vehicle
local mockCam = 'orbit'
local mockFreeCam = false
local mockVehicle = {
  getID = function() return 100 end
}

rawset(_G, 'getPlayerVehicle', function(id) return mockVehicle end)
rawset(_G, 'commands', { isFreeCamera = function() return mockFreeCam end })
rawset(_G, 'core_camera', { getActiveCamName = function() return mockCam end })
rawset(_G, 'MPVehicleGE', { isOwn = function(id) return true end })

local RD = require('beamngEarth/roads_driven')

local function resetAll()
  files = {}
  savedPretty = nil
  writeCount = 0
  renameCount = 0
  failWrite = false
  failRename = false
  logs = {}
  mockCam = 'orbit'
  mockFreeCam = false
  RD.MAX_POINTS = 50000
  RD.DRIVE_CHECK_S = 0.15
  RD.SAVE_RETRY_S = 1.0
  RD.MAX_SAVE_RETRIES = 3
  RD._clear()
end

-- ---------------------------------------------------------------------------
-- 1. Ring buffer sequence numbers, incremental delta & fast driving
-- ---------------------------------------------------------------------------
resetAll()

-- Initial sample (San Francisco: 37.7749, -122.4194)
local p0 = { lat = 37.774900, lon = -122.419400, speed = 15, vehicleId = 100 }
RD.update(1.0, p0, false)

local st = RD._state()
T.check(#st.polylines == 1, 'initial sample creates 1 polyline')
T.check(#st.polylines[1] == 1, 'initial polyline has 1 point')
T.check(st.headSeq == 1 and st.tailSeq == 1, 'initial ring cursor is 1..1')
local epoch0 = st.epoch

local uiInit = RD.uiState(0, epoch0)
T.check(uiInit.snapshot == false, 'initial empty-to-1 transition needs no snapshot')
T.check(uiInit.headSeq == 1 and uiInit.tailSeq == 1, 'uiState cursor matches ring')
T.check(uiInit.added and #uiInit.added == 1, 'uiState(0, epoch) returns initial point')

-- Small movement under 25m: ignored
RD.update(1.0, { lat = 37.774950, lon = -122.419400, speed = 15, vehicleId = 100 }, false)
T.check(RD._state().tailSeq == 1, 'movement under 25m ignored')

-- Fast driving: 4 steps between two 1s polls (~44 m each, ~44 m/s < 150 m/s limit)
RD.update(1.0, { lat = 37.775300, lon = -122.419400, speed = 44, vehicleId = 100 }, false) -- seq 2
RD.update(1.0, { lat = 37.775700, lon = -122.419400, speed = 44, vehicleId = 100 }, false) -- seq 3
RD.update(1.0, { lat = 37.776100, lon = -122.419400, speed = 44, vehicleId = 100 }, false) -- seq 4
RD.update(1.0, { lat = 37.776500, lon = -122.419400, speed = 44, vehicleId = 100 }, false) -- seq 5

local uiDelta = RD.uiState(1, epoch0)
T.check(uiDelta.snapshot == false, 'multi-point fast driving delta needs NO snapshot')
T.check(uiDelta.epoch == epoch0, 'epoch unchanged during fast driving')
T.check(uiDelta.tailSeq == 5, 'tailSeq updated to 5')
T.check(uiDelta.added and #uiDelta.added == 4, 'all 4 intermediate points returned in delta')
T.check(uiDelta.added[1][1] == 2 and uiDelta.added[4][1] == 5, 'delta sequences ordered 2..5')
T.check(RD._state().dirty == true, 'marked dirty after driving')

-- Teleport jump >= 2000m (to Oakland: 37.8044, -122.2712, ~13 km)
local odoBeforeBigJump = RD._state().totalKm
RD.update(1.0, { lat = 37.804400, lon = -122.271200, speed = 0, vehicleId = 100 }, false) -- seq 6
local uiTele = RD.uiState(5, epoch0)
T.check(uiTele.snapshot == false, 'teleport creates new segment within delta without snapshot')
T.check(uiTele.epoch == epoch0, 'epoch unchanged on teleport')
T.check(#uiTele.added == 1 and uiTele.added[1][2] == 2, 'teleport incremented segment ID to 2')
T.check(RD._state().totalKm == odoBeforeBigJump, 'big teleport does not add to odometer')

-- Full snapshot on recovery (outdated cursor or wrong epoch)
local snap = RD.uiSnapshot()
T.check(snap.epoch == epoch0 and snap.tailSeq == 6 and #snap.segments == 2, 'uiSnapshot returns structured segments')
local uiBadEpoch = RD.uiState(3, 0)
T.check(uiBadEpoch.snapshot == true and uiBadEpoch.added == nil, 'mismatched epoch requests full snapshot')

-- ---------------------------------------------------------------------------
-- 2. Short teleports (25 m - 2 km), camera-state change, vehicle change & speed
-- ---------------------------------------------------------------------------
resetAll()

RD.update(1.0, { lat = 37.770000, lon = -122.419400, speed = 20, vehicleId = 100 }, false) -- seg 1 pt 1
RD.update(1.0, { lat = 37.770400, lon = -122.419400, speed = 20, vehicleId = 100 }, false) -- seg 1 pt 2

-- 2a. Explicit onTeleport() followed by a SHORT 100 m jump (< 2000 m!)
local odoBeforeShortTele = RD._state().totalKm
RD.onTeleport()
RD.update(1.0, { lat = 37.771300, lon = -122.419400, speed = 0, vehicleId = 100 }, false) -- ~100 m jump
local stShort = RD._state()
T.check(#stShort.polylines == 2, 'explicit onTeleport breaks line even for 100 m jump')
T.check(stShort.totalKm == odoBeforeShortTele, 'short explicit teleport does not add odometer distance')

-- 2b. High implied speed jump (200 m in 0.1 s = 2000 m/s >= 150 m/s)
RD.update(1.0, { lat = 37.771700, lon = -122.419400, speed = 20, vehicleId = 100 }, false) -- extend seg 2
local odoBeforeSpeedJump = RD._state().totalKm
RD.update(0.1, { lat = 37.773500, lon = -122.419400, speed = 0, vehicleId = 100 }, false) -- ~200 m in 0.1 s
local stSpd = RD._state()
T.check(#stSpd.polylines == 3, 'implied speed >= 150 m/s breaks line for 200 m teleport')
T.check(stSpd.totalKm == odoBeforeSpeedJump, 'high implied speed jump does not add odometer distance')

-- 2c. Vehicle ID switch (Tab to another car ~80 m away)
local odoBeforeVehSwitch = RD._state().totalKm
RD.update(2.0, { lat = 37.774200, lon = -122.419400, speed = 0, vehicleId = 202 }, false)
local stVeh = RD._state()
T.check(#stVeh.polylines == 4, 'vehicleId change breaks line cleanly')
T.check(stVeh.totalKm == odoBeforeVehSwitch, 'vehicle switch does not add odometer distance')

-- 2d. Shift+C free-camera while parked (caught by DRIVE_CHECK_S before F7 drop!)
RD.update(1.0, { lat = 37.774600, lon = -122.419400, speed = 15, vehicleId = 202 }, false) -- extend seg 4
local odoBeforeF7 = RD._state().totalKm
mockFreeCam = true
RD.update(0.20, { lat = 37.774600, lon = -122.419400, speed = 0, vehicleId = 202 }, false) -- triggers periodic free-cam check
mockFreeCam = false
-- Slow F7 drop 100 m away over 2 seconds
RD.update(2.0, { lat = 37.775500, lon = -122.419400, speed = 0, vehicleId = 202 }, false)
local stF7 = RD._state()
T.check(#stF7.polylines == 5, 'Shift+C free-cam caught periodically breaks line before F7 drop')
T.check(stF7.totalKm == odoBeforeF7, 'F7 drop after free-cam does not add odometer distance')

-- ---------------------------------------------------------------------------
-- 3. 3D Map / Camera view frame guard
-- ---------------------------------------------------------------------------
local odoBeforeCam = RD._state().totalKm
local countBeforeCam = #RD._state().polylines
RD.update(1.0, { lat = 37.850000, lon = -122.250000, speed = 0, camera = true }, false)
local stCam = RD._state()
T.check(#stCam.polylines == countBeforeCam, '3D map does not add polylines')
T.check(stCam.totalKm == odoBeforeCam, '3D map does not add to odometer')

-- ---------------------------------------------------------------------------
-- 4. Atomic save (temp file + rename), failure recovery & bounded retries
-- ---------------------------------------------------------------------------
resetAll()

RD.update(1.0, { lat = 37.770000, lon = -122.419400, speed = 15 }, false)
RD.update(1.0, { lat = 37.770400, lon = -122.419400, speed = 15 }, false)
T.check(writeCount == 0, 'no save while driving at speed')

-- Simulate write failure on pause -> dirty stays true, retries bounded!
failWrite = true
RD.update(0.1, { lat = 37.770400, lon = -122.419400, speed = 0 }, true) -- pause attempt 1
T.check(RD._state().dirty == true, 'dirty stays true when write fails (drive preserved)')
T.check(RD._state().saveFails == 1, 'saveFails incremented to 1')
T.check(writeCount == 1, 'attempt 1 ran')
T.check(#logs == 1, 'failure logged once')

-- Frame 0.1 s later during pause -> throttled by SAVE_RETRY_S
RD.update(0.1, { lat = 37.770400, lon = -122.419400, speed = 0 }, true)
T.check(writeCount == 1, 'retry throttled before SAVE_RETRY_S')

-- Wait >= 1.0s -> retry 2 and retry 3
RD.update(1.1, { lat = 37.770400, lon = -122.419400, speed = 0 }, true) -- attempt 2
RD.update(1.1, { lat = 37.770400, lon = -122.419400, speed = 0 }, true) -- attempt 3
T.check(writeCount == 3 and RD._state().saveFails == 3, 'bounded to 3 consecutive retries')

-- Further pause frames do NOT hammer disk after MAX_SAVE_RETRIES
RD.update(2.0, { lat = 37.770400, lon = -122.419400, speed = 0 }, true)
T.check(writeCount == 3, 'stops retrying once MAX_SAVE_RETRIES reached')

-- Now write starts working and player ends mission (force=true) -> saves atomically!
failWrite = false
local okForce = RD.save(true)
T.check(okForce == true, 'forced save succeeds once disk recovers')
T.check(RD._state().dirty == false, 'dirty cleared ONLY after confirmed write+rename')
T.check(RD._state().saveFails == 0, 'saveFails reset after success')
T.check(savedPretty == false, 'compact JSON written')
T.check(renameCount == 1, 'atomic FS:renameFile executed')
T.check(files[RD.FILE] ~= nil and files[RD.FILE .. '.tmp'] == nil, 'final file present and tmp cleaned up')

-- Test rename failure preserves dirty and removes stale tmp
RD.update(1.0, { lat = 37.770800, lon = -122.419400, speed = 15 }, false)
failRename = true
local okRenameFail = RD.save()
T.check(okRenameFail == false, 'rename failure returns false')
T.check(RD._state().dirty == true, 'dirty preserved on rename failure')
T.check(files[RD.FILE .. '.tmp'] == nil, 'stale tmp removed on rename failure')
failRename = false
T.check(RD.save() == true and RD._state().dirty == false, 'recovers cleanly when rename works')

-- Test stopped debounce (stopped >= 2s AND >= 5 min since lastSave)
RD.update(1.0, { lat = 37.771200, lon = -122.419400, speed = 15 }, false)
local wcBeforeStop = writeCount
RD.update(5.0, { lat = 37.771200, lon = -122.419400, speed = 0 }, false)
T.check(writeCount == wcBeforeStop, 'red light stop < 5 min since lastSave skips save')
RD.update(300.0, { lat = 37.771200, lon = -122.419400, speed = 0 }, false)
T.check(writeCount == wcBeforeStop + 1, 'stopped >= 2s & >= 5min triggers save')

-- ---------------------------------------------------------------------------
-- 5. Ring buffer eviction at capacity (no snapshot churn!)
-- ---------------------------------------------------------------------------
resetAll()
RD.MAX_POINTS = 5

RD.update(1.0, { lat = 37.770000, lon = -122.419400, speed = 15 }, false) -- seq 1
RD.update(1.0, { lat = 37.770400, lon = -122.419400, speed = 15 }, false) -- seq 2
RD.update(1.0, { lat = 37.770800, lon = -122.419400, speed = 15 }, false) -- seq 3
RD.update(1.0, { lat = 37.771200, lon = -122.419400, speed = 15 }, false) -- seq 4
RD.update(1.0, { lat = 37.771600, lon = -122.419400, speed = 15 }, false) -- seq 5

local ep = RD._state().epoch
T.check(#RD._state().polylines[1] == 5, '5 points reached at capacity')

-- Drive 6th & 7th points: ring evicts seq 1 & 2 cleanly while staying incremental!
RD.update(1.0, { lat = 37.772000, lon = -122.419400, speed = 15 }, false) -- seq 6, headSeq -> 2
RD.update(1.0, { lat = 37.772400, lon = -122.419400, speed = 15 }, false) -- seq 7, headSeq -> 3

local stEvict = RD._state()
T.check(stEvict.headSeq == 3 and stEvict.tailSeq == 7, 'ring buffer window shifted cleanly to 3..7')
T.check(#stEvict.polylines[1] == 5, 'active line maintains capacity of 5 points')
T.near(stEvict.polylines[1][1][1], 37.770800, 0.0001, 'oldest surviving point is seq 3')
T.near(stEvict.polylines[1][5][1], 37.772400, 0.0001, 'newest point is seq 7')

-- Incremental poll from seq 5 gets headSeq = 3 (evict 1 & 2) + added [6, 7], snapshot = false!
local uiEvict = RD.uiState(5, ep)
T.check(uiEvict.snapshot == false, 'eviction at capacity stays incremental without snapshot')
T.check(uiEvict.epoch == ep, 'epoch unchanged on capacity eviction')
T.check(uiEvict.headSeq == 3 and uiEvict.tailSeq == 7, 'uiState sends eviction cursor 3 and tail 7')
T.check(uiEvict.added and #uiEvict.added == 2, 'delta contains new points 6 and 7')

-- Poll from outdated cursor behind eviction window (seq 1 < headSeq - 1 = 2) -> triggers recovery snapshot
local uiStale = RD.uiState(1, ep)
T.check(uiStale.snapshot == true, 'cursor behind eviction window triggers recovery snapshot')

-- Load roundtrip preserves persisted polylines & resets epoch
local savedCount = writeCount
RD.save(true)
local persisted = files[RD.FILE]
T.check(persisted and #persisted.polylines == 1, 'persisted file has 1 polyline')
RD._clear()
local stLoaded = RD.uiState(0, 0)
T.check(stLoaded.tailSeq == 5 and stLoaded.snapshot == true, 'reloading from disk populates ring and flags initial snapshot')

T.done('test_roads_driven')
