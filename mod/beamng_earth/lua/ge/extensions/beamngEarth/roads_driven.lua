-- Roads Driven Tracker (Issue #365): tracks where the player has driven on the map,
-- maintaining an exploration odometer and visited route polylines. Persists across sessions.
local M = {}

M.FILE = '/settings/beamngEarth_driven.json'
M.VERSION = 1
M.MIN_STEP_M = 25.0            -- add point when moved at least this far from previous point
M.TELEPORT_GAP_M = 2000.0      -- jumps larger than this start a new polyline segment
M.MAX_IMPLIED_SPEED_MS = 150.0 -- implied speed >= 150 m/s (~540 km/h) breaks line (catches 25 m - 2 km teleports)
M.MAX_POINTS = 50000           -- ring buffer point capacity across all segments
M.DRIVE_CHECK_S = 0.15         -- periodic free-cam / spectator check interval (s)
M.SAVE_RETRY_S = 1.0           -- minimum delay between failed auto-save retries (s)
M.MAX_SAVE_RETRIES = 3         -- max consecutive failed write attempts before waiting for new data

local totalKm = 0
local sessionKm = 0

-- Ring buffer of recorded points: each entry is { seq, segId, lat, lon }
local ring = {}
local ringCap = M.MAX_POINTS
local headSeq = 1              -- eviction cursor: oldest sequence number currently in buffer
local tailSeq = 0              -- newest sequence number pushed (0 when empty)
local curSeg = 0               -- active polyline segment ID (0 = none / line break pending)
local nextSegId = 0            -- monotonic polyline segment ID generator
local epoch = 1                -- bumped only on load / _clear / full rebuild

local lastLat, lastLon = nil, nil
local lastVehId = nil
local dirty = false
local clock = 0
local activeClock = 0          -- advances only while unpaused (detects paused/editor jumps cleanly)
local lastSampleActiveClock = nil
local lastDriveCheck = 0
local lastSave = 0
local lastSaveTry = nil
local saveFails = 0
local stoppedFor = 0
local loaded = false

-- Check if player is actively driving their own car (not free-cam, not spectating in BeamMP)
local function isDrivingVehicle()
  local gpv = rawget(_G, 'getPlayerVehicle')
  local veh = gpv and gpv(0)
  if not veh then return false end

  -- Check if view is free camera (Shift+C)
  local c = rawget(_G, 'commands')
  if c and c.isFreeCamera then
    local ok, v = pcall(c.isFreeCamera)
    if ok and v then return false end
  end
  local cam = rawget(_G, 'core_camera')
  if cam and cam.getActiveCamName then
    local ok, name = pcall(cam.getActiveCamName)
    if ok and name == 'free' then return false end
  end

  -- In BeamMP: check if the vehicle belongs to this player (not spectating another player)
  local id = veh.getID and veh:getID()
  local mp = rawget(_G, 'MPVehicleGE')
  if id and type(mp) == 'table' and type(mp.isOwn) == 'function' then
    local ok, own = pcall(mp.isOwn, id)
    if ok and not own then return false end
  end

  return true
end
M.isDrivingVehicle = isDrivingVehicle

-- Haversine distance in metres between (lat1, lon1) and (lat2, lon2)
local function distM(lat1, lon1, lat2, lon2)
  local phi1 = math.rad(lat1)
  local phi2 = math.rad(lat2)
  local dphi = math.rad(lat2 - lat1)
  local dlam = math.rad(lon2 - lon1)
  local a = math.sin(dphi / 2)^2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlam / 2)^2
  return 6371000 * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
end
M.distM = distM

-- Quantize to 6 decimal places (~11 cm resolution; shrinks JSON disk & IPC payload by ~40%)
local function quantize6(v)
  return math.floor(v * 1000000 + 0.5) / 1000000
end
M.quantize6 = quantize6

-- Enforce current MAX_POINTS capacity on the ring buffer
local function trimPoints()
  local cap = math.max(1, math.floor(tonumber(M.MAX_POINTS) or 50000))
  local count = (tailSeq >= headSeq) and (tailSeq - headSeq + 1) or 0
  if cap == ringCap and count <= cap then return end

  local newRing = {}
  local startSeq = headSeq
  if count > cap then
    startSeq = tailSeq - cap + 1
  end
  for s = startSeq, tailSeq do
    newRing[((s - 1) % cap) + 1] = ring[((s - 1) % ringCap) + 1]
  end
  ring = newRing
  ringCap = cap
  headSeq = startSeq
  -- If active segment was completely evicted, clear curSeg
  if curSeg > 0 and tailSeq < headSeq then
    curSeg = 0
  end
end
M.trimPoints = trimPoints

local function pushPoint(segId, lat, lon)
  trimPoints()
  tailSeq = tailSeq + 1
  if (tailSeq - headSeq + 1) > ringCap then
    headSeq = tailSeq - ringCap + 1
  end
  ring[((tailSeq - 1) % ringCap) + 1] = { tailSeq, segId, lat, lon }
end

local function buildPolylines(minPts)
  local req = minPts or 1
  local lines = {}
  local cur = nil
  local curId = nil
  for s = headSeq, tailSeq do
    local e = ring[((s - 1) % ringCap) + 1]
    if e then
      if e[2] ~= curId then
        if cur and #cur >= req then lines[#lines + 1] = cur end
        curId = e[2]
        cur = {}
      end
      cur[#cur + 1] = { e[3], e[4] }
    end
  end
  if cur and #cur >= req then lines[#lines + 1] = cur end
  return lines
end

local function breakLine()
  curSeg = 0
  lastLat, lastLon = nil, nil
  lastVehId = nil
  lastSampleActiveClock = nil
end

function M.onTeleport()
  breakLine()
end

function M.load()
  if loaded then return end
  loaded = true
  ring = {}
  ringCap = math.max(1, math.floor(tonumber(M.MAX_POINTS) or 50000))
  headSeq = 1
  tailSeq = 0
  curSeg = 0
  nextSegId = 0

  local rf = rawget(_G, 'jsonReadFile')
  if not rf then
    epoch = epoch + 1
    return
  end
  local ok, data = pcall(rf, M.FILE)
  if ok and type(data) == 'table' then
    totalKm = tonumber(data.totalKm) or 0
    if type(data.polylines) == 'table' then
      for _, line in ipairs(data.polylines) do
        if type(line) == 'table' and #line >= 2 then
          local clean = {}
          for _, pt in ipairs(line) do
            if type(pt) == 'table' and tonumber(pt[1]) and tonumber(pt[2]) then
              clean[#clean + 1] = { tonumber(pt[1]), tonumber(pt[2]) }
            end
          end
          if #clean >= 2 then
            nextSegId = nextSegId + 1
            for _, pt in ipairs(clean) do
              pushPoint(nextSegId, pt[1], pt[2])
            end
          end
        end
      end
    end
  end
  epoch = epoch + 1
end

-- Save compact JSON via temp-file + atomic FS:renameFile.
-- Clears dirty ONLY after a confirmed write+rename; logs warnings with bounded retries.
function M.save(force)
  if not dirty then return true end
  local write = rawget(_G, 'jsonWriteFile')
  if not write then return false end
  if not force and saveFails >= M.MAX_SAVE_RETRIES then
    return false
  end

  trimPoints()
  local data = {
    version = M.VERSION,
    totalKm = math.floor(totalKm * 100) / 100,
    polylines = buildPolylines(2),
  }

  local fs = rawget(_G, 'FS')
  local okWrite = false
  local errMsg = nil

  if fs and fs.renameFile then
    local tmp = M.FILE .. '.tmp'
    local okW, resW = pcall(write, tmp, data, false)
    if not okW or resW == false then
      errMsg = 'tmp write failed: ' .. tostring(resW)
    elseif fs.fileExists and not fs:fileExists(tmp) then
      errMsg = 'tmp file missing after write'
    else
      local okR, moved = pcall(fs.renameFile, fs, tmp, M.FILE)
      if okR and (moved == 0 or moved == true) then
        okWrite = true
      else
        errMsg = 'rename failed: ' .. tostring(moved)
      end
    end
    if not okWrite and fs.fileExists and fs:fileExists(tmp) and fs.removeFile then
      pcall(fs.removeFile, fs, tmp)
    end
  else
    -- Fallback when FS:renameFile is unavailable (e.g. minimal unit test stub)
    local okW, resW = pcall(write, M.FILE, data, false)
    if okW and resW ~= false then
      okWrite = true
    else
      errMsg = 'write failed: ' .. tostring(resW)
    end
  end

  lastSaveTry = clock
  if okWrite then
    dirty = false
    saveFails = 0
    lastSave = clock
    return true
  end

  saveFails = saveFails + 1
  local lg = rawget(_G, 'log')
  if lg then
    lg('W', 'beamngEarth', string.format('roads_driven: save failed (%d/%d): %s',
      saveFails, M.MAX_SAVE_RETRIES, tostring(errMsg)))
  end
  return false
end

-- Called each frame from core.lua: onUpdate(dtReal, dtSim)
function M.update(dtReal, player, isPaused)
  local dt = tonumber(dtReal) or 0
  clock = clock + dt
  if not isPaused then
    activeClock = activeClock + dt
  end
  if not loaded then M.load() end

  -- Ignore when player object is missing or when in camera/view frame (e.g. 3D map / no-car camera)
  if not player or not player.lat or not player.lon or player.camera then
    breakLine()
    return
  end

  -- Vehicle change (e.g. Tab switching between parked cars) always starts a new segment
  local vehId = player.vehicleId
  if lastVehId ~= nil and vehId ~= lastVehId then
    breakLine()
  end

  -- Periodic driving-state poll catches free-cam (Shift+C) or BeamMP spectate before F7 drop
  if lastLat ~= nil and (clock - lastDriveCheck) >= M.DRIVE_CHECK_S then
    lastDriveCheck = clock
    if not isDrivingVehicle() then
      breakLine()
      return
    end
  end

  local lat, lon = player.lat, player.lon
  if not lastLat or not lastLon then
    lastDriveCheck = clock
    if not isDrivingVehicle() then return end
    lastLat, lastLon = lat, lon
    lastVehId = vehId
    lastSampleActiveClock = activeClock
    nextSegId = nextSegId + 1
    curSeg = nextSegId
    pushPoint(curSeg, quantize6(lat), quantize6(lon))
    return
  end

  -- Fast delta check before expensive haversine:
  -- 25m at the equator is ~0.000225 deg. If |dlat| < 0.00015 and |dlon| < 0.00015,
  -- vehicle moved at most ~24m anywhere on Earth, so distance cannot be >= 25m.
  local dlat = math.abs(lat - lastLat)
  local dlon = math.abs(lon - lastLon)
  if dlat >= 0.00015 or dlon >= 0.00015 then
    local d = distM(lastLat, lastLon, lat, lon)
    if d >= M.MIN_STEP_M then
      lastDriveCheck = clock
      if not isDrivingVehicle() then
        breakLine()
        return
      end

      local dtMove = math.max(activeClock - (lastSampleActiveClock or activeClock), 0.001)
      local impliedSpeed = d / dtMove

      if d >= M.TELEPORT_GAP_M or impliedSpeed >= M.MAX_IMPLIED_SPEED_MS then
        -- Teleport or unhooked jump (25 m - 2 km via F7 / editor / teleport): start a separate segment
        nextSegId = nextSegId + 1
        curSeg = nextSegId
        pushPoint(curSeg, quantize6(lat), quantize6(lon))
      else
        local km = d / 1000
        sessionKm = sessionKm + km
        totalKm = totalKm + km
        if curSeg == 0 then
          nextSegId = nextSegId + 1
          curSeg = nextSegId
          pushPoint(curSeg, quantize6(lastLat), quantize6(lastLon))
        end
        pushPoint(curSeg, quantize6(lat), quantize6(lon))
        dirty = true
        saveFails = 0
      end
      lastLat, lastLon = lat, lon
      lastVehId = vehId
      lastSampleActiveClock = activeClock
    end
  end

  -- Persist on pause, or when stopped for >= 2s and >= 5 min since last save
  local speed = player.speed or 0
  if speed < 0.5 then
    stoppedFor = stoppedFor + dt
  else
    stoppedFor = 0
  end

  if dirty then
    local canRetry = saveFails < M.MAX_SAVE_RETRIES and
                     (saveFails == 0 or lastSaveTry == nil or (clock - lastSaveTry) >= M.SAVE_RETRY_S)
    if canRetry then
      if isPaused then
        stoppedFor = 0
        M.save()
      elseif stoppedFor >= 2.0 and (clock - lastSave) >= 300.0 then
        stoppedFor = 0
        M.save()
      end
    end
  end
end

-- Lightweight state + incremental ring delta since (sinceSeq, sinceEpoch)
function M.uiState(sinceSeq, sinceEpoch)
  if not loaded then M.load() end
  local res = {
    totalKm = math.floor(totalKm * 10) / 10,
    sessionKm = math.floor(sessionKm * 10) / 10,
    epoch = epoch,
    headSeq = headSeq,
    tailSeq = tailSeq,
  }
  local sSeq = tonumber(sinceSeq)
  local sEpoch = tonumber(sinceEpoch)
  if sSeq ~= nil and sEpoch ~= nil then
    if tailSeq < headSeq then
      res.snapshot = false
    elseif sEpoch == epoch and sSeq >= (headSeq - 1) and sSeq <= tailSeq then
      if sSeq < tailSeq then
        local added = {}
        for s = sSeq + 1, tailSeq do
          local e = ring[((s - 1) % ringCap) + 1]
          if e then added[#added + 1] = e end
        end
        res.added = added
      end
      res.snapshot = false
    else
      res.snapshot = true
    end
  end
  return res
end

-- Full snapshot requested only on init or recovery when UI cursor leaves ring window
function M.uiSnapshot()
  if not loaded then M.load() end
  local segs = {}
  local cur = nil
  local curId = nil
  for s = headSeq, tailSeq do
    local e = ring[((s - 1) % ringCap) + 1]
    if e then
      if e[2] ~= curId then
        curId = e[2]
        cur = { id = curId, startSeq = e[1], pts = {} }
        segs[#segs + 1] = cur
      end
      cur.pts[#cur.pts + 1] = { e[3], e[4] }
    end
  end
  return {
    epoch = epoch,
    headSeq = headSeq,
    tailSeq = tailSeq,
    segments = segs,
  }
end

-- Convenience helper returning plain polylines array
function M.uiLines()
  if not loaded then M.load() end
  return buildPolylines(1)
end

function M.reset()
  if dirty then M.save(true) end
  breakLine()
  dirty = false
end

-- Test helpers (used by mod/tests/test_roads_driven.lua)
function M._state()
  local lines = buildPolylines(1)
  local active = (curSeg > 0 and #lines > 0) and lines[#lines] or nil
  return {
    totalKm = totalKm,
    sessionKm = sessionKm,
    polylines = lines,
    currentLine = active,
    dirty = dirty,
    clock = clock,
    activeClock = activeClock,
    lastSave = lastSave,
    stoppedFor = stoppedFor,
    saveFails = saveFails,
    headSeq = headSeq,
    tailSeq = tailSeq,
    epoch = epoch,
    curSeg = curSeg,
  }
end

function M._clear()
  totalKm = 0
  sessionKm = 0
  ring = {}
  ringCap = math.max(1, math.floor(tonumber(M.MAX_POINTS) or 50000))
  headSeq = 1
  tailSeq = 0
  curSeg = 0
  nextSegId = 0
  epoch = epoch + 1
  lastLat, lastLon = nil, nil
  lastVehId = nil
  dirty = false
  clock = 0
  activeClock = 0
  lastSampleActiveClock = nil
  lastDriveCheck = 0
  lastSave = 0
  lastSaveTry = nil
  saveFails = 0
  stoppedFor = 0
  loaded = false
end

return M
