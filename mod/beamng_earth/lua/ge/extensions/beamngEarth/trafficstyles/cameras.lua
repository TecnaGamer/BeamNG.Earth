-- Traffic Driver Styles: real speed cameras (OpenStreetMap highway=speed_camera), so traffic slows for them and the
-- player is told of one ahead. Offline only: the mod makes no network request of its own. The cameras come from CSV
-- files (tab-separated latitude, longitude, maxspeed, direction a line): the ones shipped with it (DATA_DIR, made
-- offline by the maintainer tool tools/update_cameras.py; data/NOTICE.md: OpenStreetMap, ODbL) and any the player puts
-- in the user folder (USER_DIR). Reading is bounded and streamed: at most MAX_USER_FILES files there; each file is read
-- in pieces of CHUNK_BYTES (at most BATCH_BYTES and BATCH_LINES lines a frame), never more than MAX_FILE_BYTES + 1
-- bytes of it (a file known by its size to be over the cap is not opened at all); at most MAX_ROWS cameras in all. A
-- file over a cap or with no camera in it is left out whole, and a new reading replaces the data in use only once it
-- is complete. A file's cameras go into their tiles a batch a frame too (INDEX_BATCH), at most MAX_TILE_ROWS a tile
-- (the rest left out and counted): review of PR #1620, no frame indexes a whole file and no tile grows without bound. Tiles of TILE_DEG; only the tiles within NEED_M of the player are held, and the cameras within NEAR_M
-- of it are worked out in game coordinates (BeamNG.Earth's api.toGame: they change when its world's origin moves)
-- every NEAR_S.
local i18n = require('beamngEarth/i18n')

local C = {}

C.TILE_DEG = 0.1
C.NEED_M = 3000          -- the tiles any part of which is this close to the player are held
C.NEAR_M = 2000          -- cameras this close to the player are worked out in game coordinates ...
C.NEAR_S = 2             -- ... this often
C.DATA_DIR = '/lua/ge/extensions/beamngEarth/trafficstyles/data/'
C.USER_DIR = '/trafficDriverStyles/cameras/'
C.MAX_USER_FILES = 8
C.MAX_FILE_BYTES = 8 * 1024 * 1024
C.MAX_ROWS = 200000
C.BATCH_LINES = 2000
C.CHUNK_BYTES = 64 * 1024     -- one read from a file
C.BATCH_BYTES = 256 * 1024    -- at most this much read in one frame
C.MAX_LINE_BYTES = 512        -- a longer line is no camera: dropped without being kept whole
C.INDEX_BATCH = 2000          -- cameras put into their tiles in one frame
C.MAX_TILE_ROWS = 1000        -- cameras in one tile at most (the bundled Russian data: 109 in the densest, Moscow)

-- Slowing for a camera: a car is "at" one ahead within AHEAD_COS of its way (about 25 degrees) and within its look
-- distance; still at it until AFTER_M past it. Its cap there: the camera's limit (its own maxspeed, else the road's)
-- plus the style's margin (km/h); calm drivers keep to their own cap, which is never over the limit.
C.AHEAD_COS = 0.9
C.AFTER_M = 25
C.SIDE_M = 40            -- at most this far to the side of the car's way (another road's camera is not its)
C.MARGIN_KMH = { normal = 9, reckless = 15 }
-- The player: told once of a camera ahead within WARN_M (and within WARN_COS of the car's way)
C.WARN_M = 500
C.WARN_COS = 0.85

local tiles = {}         -- key -> { list = { { lat, lon, ms, dir } } }: the tiles round the player only
local near = {}          -- { { x, y, ms, key } } in game coordinates, round the player
local nearAt = -1e9
local warned = {}        -- camera key -> true (told the player)
local clock = 0
C.stats = { bundled = 0, cameras = 0, files = 0, skipped = 0, lastSkip = nil, loading = false, reads = 0, tileCapped = 0 }

local function tileOf(lat, lon)
  return math.floor(lat / C.TILE_DEG), math.floor(lon / C.TILE_DEG)
end
function C.tileKey(ty, tx) return string.format('%d_%d', ty, tx) end

-- Pure: the tiles any part of which is within m metres of lat, lon. -> { { ty, tx } }
function C.tilesNear(lat, lon, m)
  local dLat = m / 111320
  local dLon = m / (111320 * math.max(0.05, math.cos(math.rad(lat))))
  local y0, x0 = tileOf(lat - dLat, lon - dLon)
  local y1, x1 = tileOf(lat + dLat, lon + dLon)
  local out = {}
  for ty = y0, y1 do for tx = x0, x1 do out[#out + 1] = { ty, tx } end end
  return out
end

-- maxspeed by a country's road class (OpenStreetMap's implicit values), km/h
C.IMPLICIT_KMH = { ['RU:urban'] = 60, ['RU:rural'] = 90, ['RU:motorway'] = 110, ['RU:living_street'] = 20,
                   ['BY:urban'] = 60, ['BY:rural'] = 90, ['BY:motorway'] = 110, ['UA:urban'] = 50, ['UA:rural'] = 90,
                   ['UA:motorway'] = 130, ['KZ:urban'] = 60, ['KZ:rural'] = 90, ['KZ:motorway'] = 110 }

local function speedOf(m)
  local imp = C.IMPLICIT_KMH[tostring(m or '')]
  if imp then return imp / 3.6 end
  local n = tonumber(tostring(m or ''):match('^%s*(%d+%.?%d*)'))
  if not n then return nil end
  if tostring(m):find('mph') then n = n * 1.609 end
  if n <= 0 or n >= 200 then return nil end
  return n / 3.6
end

-- Pure: one CSV line -> a camera | nil (not one: a header, a blank or a bad line)
function C.parseLine(line)
  local a, b, c, d = tostring(line or ''):match('^([^\t]*)\t([^\t]*)\t?([^\t]*)\t?([^\t]*)')
  local lat, lon = tonumber(a), tonumber(b)
  if lat and lon and math.abs(lat) <= 90 and math.abs(lon) <= 180 then
    return { lat = lat, lon = lon, ms = speedOf(c), dir = tonumber(d) }
  end
  return nil
end

-- Pure: a whole CSV text -> { { lat, lon, ms, dir } } (at most maxRows, default MAX_ROWS; the second value: cut short)
function C.parseCsv(body, maxRows)
  maxRows = maxRows or C.MAX_ROWS
  local list = {}
  for line in tostring(body or ''):gmatch('[^\r\n]+') do
    local cam = C.parseLine(line)
    if cam then
      if #list >= maxRows then return list, true end
      list[#list + 1] = cam
    end
  end
  return list, false
end


------------------------------------------------------------------------------------------------------------------------
-- The files: the shipped ones and the user's, read a batch a frame into a new set of tiles, which replaces the one in
-- use when complete.

local active = nil       -- key -> list (the cameras by tile in use), nil before the first reading is complete
-- the reading under way: { files, fi, data, n, filesRead } and, for the file being read, { path, h (its handle),
-- buf, pos (the text read but not yet parsed), bytes (read from it so far), eof, junk (in an overlong line), fileList }
local loading = nil

-- A text already in memory as a file handle (read(self, n) -> the next n bytes | nil at the end; close(self)): the
-- fallback below and the tests.
local function textFile(text)
  local pos = 1
  return {
    read = function(_, n)
      if pos > #text then return nil end
      local s = text:sub(pos, pos + n - 1)
      pos = pos + #s
      return s
    end,
    close = function() end,
  }
end
C._textFile = textFile

-- path, its size (nil: not known) -> a handle read in pieces | nil. The game's io.open (its virtual file system); with
-- no io.open, the whole file through readFile, but only when its size is known and within the cap (a file of unknown
-- size is never read whole).
local function defaultOpener(path, size)
  if io and io.open then
    local ok, f = pcall(io.open, path, 'rb')
    if ok and f then return f end
  end
  if readFile and size and size <= C.MAX_FILE_BYTES then
    local text = readFile(path)
    if type(text) == 'string' then return textFile(text) end
  end
  return nil
end
local fileOpener = defaultOpener
local fileLister = function(dir)
  if FS and FS.findFiles then
    -- (the user's folder: any file, whatever name a download kept; the lines not of a camera are left out)
    local ok, list = pcall(FS.findFiles, FS, dir, dir == C.USER_DIR and '*' or '*.csv', 0, false, false)
    if ok and type(list) == 'table' then return list end
  end
  return {}
end
local fileSize = function(path)                -- (nil: not known; then the bytes read are counted against the cap)
  if FS and FS.stat then
    local ok, st = pcall(FS.stat, FS, path)
    if ok and type(st) == 'table' and tonumber(st.filesize) then return tonumber(st.filesize) end
  end
  return nil
end

local function closeFile(L)
  if L and L.h then pcall(L.h.close, L.h) end
  if L then L.path, L.h, L.buf, L.pos, L.fileList = nil, nil, nil, nil, nil end
end
local function stopLoad()
  closeFile(loading)
  loading = nil
end

-- (tests) opener(path, size) -> handle | nil (nil: the game's), lister(dir) -> { path }, sizer(path) -> bytes | nil
function C._setFiles(opener, lister, sizer)
  stopLoad()
  fileOpener, fileLister = opener or defaultOpener, lister
  fileSize = sizer or function() return nil end
  active = nil
end

local function skip(path, why)
  C.stats.skipped = C.stats.skipped + 1
  C.stats.lastSkip = tostring(path):match('[^/]*$') .. ': ' .. why
end

-- Pure-ish: the files to read: every CSV shipped, then at most MAX_USER_FILES of the user's (sorted by name)
local function fileList()
  local out = {}
  local shipped = fileLister(C.DATA_DIR) or {}
  table.sort(shipped)
  for _, p in ipairs(shipped) do out[#out + 1] = p end
  local user = fileLister(C.USER_DIR) or {}
  table.sort(user)
  for i, p in ipairs(user) do
    if i > C.MAX_USER_FILES then skip(p, 'over ' .. C.MAX_USER_FILES .. ' files') else out[#out + 1] = p end
  end
  return out
end

local function startLoad()
  stopLoad()
  C.stats.skipped, C.stats.lastSkip = 0, nil
  loading = { files = fileList(), fi = 0, data = {}, n = 0, filesRead = 0 }
  C.stats.loading = true
end

-- The next file opened (one known by its size to be over MAX_FILE_BYTES is left out unopened); nil: no more files
local function nextFile(L)
  while true do
    L.fi = L.fi + 1
    local path = L.files[L.fi]
    if not path then return nil end
    local size = fileSize(path)
    if size and size > C.MAX_FILE_BYTES then
      skip(path, 'over ' .. C.MAX_FILE_BYTES .. ' bytes')
    else
      local ok, h = pcall(fileOpener, path, size)
      if not ok or h == nil then
        skip(path, 'unreadable')
      else
        L.path, L.h, L.buf, L.pos, L.bytes, L.eof, L.junk, L.fileList = path, h, '', 1, 0, false, false, {}
        return true
      end
    end
  end
end

-- A file finished (closed): its cameras queued for the new tiles (indexStep), unless why (left out whole: over a cap,
-- unreadable) or it had none. (MAX_ROWS is checked as the cameras are read: a file within it here keeps the total
-- within it.)
local function fileDone(L, why)
  local list, path = L.fileList, L.path
  closeFile(L)
  if why then
    skip(path, why)
  elseif #list == 0 then
    skip(path, 'no cameras')
  else
    L.index = { list = list, i = 1 }
    L.n = L.n + #list
    L.filesRead = L.filesRead + 1
  end
end

-- At most `budget` queued cameras into their tiles (MAX_TILE_ROWS a tile: the rest left out). -> how many were taken
local function indexStep(L, budget)
  local q = L.index
  local list, i = q.list, q.i
  local last = math.min(#list, i + budget - 1)
  for k = i, last do
    local cam = list[k]
    local key = C.tileKey(tileOf(cam.lat, cam.lon))
    local t = L.data[key]
    if not t then t = {} L.data[key] = t end
    if #t < C.MAX_TILE_ROWS then
      t[#t + 1] = cam
    else
      L.n, L.capped = L.n - 1, (L.capped or 0) + 1
    end
  end
  q.i = last + 1
  if q.i > #list then L.index = nil end
  return last - i + 1
end

-- One frame of reading: at most BATCH_LINES lines parsed and BATCH_BYTES read. True once the reading is complete (and
-- in use).
function C.loadStep()
  local L = loading
  if not L then return true end
  local lines, readNow, indexed = 0, 0, 0
  while lines < C.BATCH_LINES do
    if L.index then
      -- (the last file's cameras into their tiles first, a batch a frame; the next file once they are all in)
      if indexed >= C.INDEX_BATCH then return false end
      indexed = indexed + indexStep(L, C.INDEX_BATCH - indexed)
      if L.index then return false end
    end
    if not L.h then
      if not nextFile(L) then
        active, loading = L.data, nil
        C.stats.bundled, C.stats.files, C.stats.loading = L.n, L.filesRead, false
        C.stats.tileCapped = L.capped or 0
        C.stats.reads = C.stats.reads + 1
        tiles, nearAt = {}, -1e9
        return true
      end
    end
    local e = L.buf:find('\n', L.pos, true)
    if e or (L.eof and L.pos <= #L.buf) then
      -- a whole line (or the last one, with no line end)
      local line = L.buf:sub(L.pos, (e or #L.buf + 1) - 1)
      L.pos = e and e + 1 or #L.buf + 1
      lines = lines + 1
      if L.junk then
        L.junk = false                         -- (the end of an overlong line: not a camera)
      else
        local cam = C.parseLine((line:gsub('\r$', '')))
        if cam then
          L.fileList[#L.fileList + 1] = cam
          if L.n + #L.fileList > C.MAX_ROWS then fileDone(L, 'over ' .. C.MAX_ROWS .. ' cameras in all') end
        end
      end
    elseif L.eof then
      fileDone(L)
    else
      -- more of the file: at most CHUNK_BYTES, never past MAX_FILE_BYTES + 1 in all (one byte over: left out)
      if readNow >= C.BATCH_BYTES then return false end
      local rest = L.buf:sub(L.pos)
      if #rest > C.MAX_LINE_BYTES then rest, L.junk = '', true end
      local want = math.min(C.CHUNK_BYTES, C.MAX_FILE_BYTES + 1 - L.bytes)
      local ok, chunk = pcall(L.h.read, L.h, want)
      if not ok or (chunk ~= nil and type(chunk) ~= 'string') then
        fileDone(L, 'unreadable')
      elseif chunk == nil or chunk == '' then
        L.eof, L.buf, L.pos = true, rest, 1
      else
        L.bytes, readNow = L.bytes + #chunk, readNow + #chunk
        if L.bytes > C.MAX_FILE_BYTES then
          fileDone(L, 'over ' .. C.MAX_FILE_BYTES .. ' bytes')
        else
          L.buf, L.pos = rest .. chunk, 1
        end
      end
    end
  end
  return false
end

-- The files read again (the window's "Reload cameras"): the data in use stays until the new reading is complete
function C.reload() startLoad() end

-- Read everything at once (tests): the number of cameras
function C.loadBundled()
  startLoad()
  while not C.loadStep() do end
  return C.stats.bundled
end

------------------------------------------------------------------------------------------------------------------------
-- Each frame: api (BeamNG.Earth's), dt. Reads the files a batch at a time; keeps the tiles round the player, the cameras
-- near it in game coordinates.

function C.update(dt, api)
  clock = clock + (dt or 0)
  if active == nil and loading == nil then startLoad() end
  if loading then C.loadStep() end
  if not (api and api.pose and api.toGame) then return end
  if clock - nearAt < C.NEAR_S then return end
  if api.rebasing and api.rebasing() then return end
  local okP, p = pcall(api.pose)
  if not okP or type(p) ~= 'table' or not p.lat then return end
  nearAt = clock
  -- only the tiles round the player now (the ones left behind dropped)
  local now = {}
  for _, t in ipairs(C.tilesNear(p.lat, p.lon, C.NEED_M)) do
    local key = C.tileKey(t[1], t[2])
    now[key] = tiles[key] or { list = active and active[key] or {} }
  end
  tiles = now
  -- the cameras near the player, in game coordinates now
  local out, n = {}, 0
  local cosLat = math.cos(math.rad(p.lat))
  for _, tile in pairs(tiles) do
    for _, cam in ipairs(tile.list) do
      local dy, dx = (cam.lat - p.lat) * 111320, (cam.lon - p.lon) * 111320 * cosLat
      if dx * dx + dy * dy <= C.NEAR_M * C.NEAR_M then
        local okG, x, y = pcall(api.toGame, cam.lat, cam.lon, 0)
        if okG and tonumber(x) and tonumber(y) then
          n = n + 1
          out[n] = { x = x, y = y, ms = cam.ms, key = string.format('%.6f,%.6f', cam.lat, cam.lon) }
        end
      end
    end
  end
  near = out
  C.stats.cameras = n
end

function C.near() return near end

-- Pure: of the cameras cams, the nearest ahead of a car at (x, y) going (dx, dy) (unit) within look m, or the one it
-- is passing (within AFTER_M behind). -> camera, distance (negative: just past it) | nil
function C.ahead(cams, x, y, dx, dy, look)
  local best, bestD = nil, math.huge
  for _, c in ipairs(cams or {}) do
    local rx, ry = c.x - x, c.y - y
    local along = rx * dx + ry * dy
    local side = math.abs(rx * dy - ry * dx)
    local d = math.sqrt(rx * rx + ry * ry)
    if side <= C.SIDE_M and along >= -C.AFTER_M and along <= look then
      if along < 0 or d < 1 or along / d >= C.AHEAD_COS then
        if along < bestD then best, bestD = c, along end
      end
    end
  end
  return best, best and bestD or nil
end

-- Pure: a driver's cap (m/s) at a camera whose limit is camMs (nil: the road's limit roadMs).
function C.capAt(style, camMs, roadMs)
  local lim = camMs or roadMs
  if not lim then return nil end
  local margin = C.MARGIN_KMH[style]
  if style == 'calm' then return lim end
  return lim + (margin or 9) / 3.6
end

-- The player told of a camera ahead (once per camera, again after it is 1 km away). notify(text).
function C.warnPlayer(x, y, dx, dy, notify)
  for _, c in ipairs(near) do
    local rx, ry = c.x - x, c.y - y
    local d = math.sqrt(rx * rx + ry * ry)
    if d > 1000 then warned[c.key] = nil end
    if not warned[c.key] and d <= C.WARN_M and d > 20 and (rx * dx + ry * dy) / d >= C.WARN_COS then
      warned[c.key] = true
      local m = math.floor(d / 10 + 0.5) * 10
      local limit = c.ms and math.floor(c.ms * 3.6 + 0.5)
      local text = limit and i18n.t('navigation.cameraAheadLimit', { distance = m, limit = limit },
        string.format('Speed camera in %d m, limit %d km/h', m, limit))
        or i18n.t('navigation.cameraAhead', { distance = m }, string.format('Speed camera in %d m', m))
      if notify then pcall(notify, text) end
    end
  end
end

function C.tiles() return tiles end
function C._reset()
  stopLoad()
  tiles, near, nearAt, warned, clock, active = {}, {}, -1e9, {}, 0, nil
  C.stats.bundled, C.stats.cameras, C.stats.files, C.stats.skipped, C.stats.lastSkip, C.stats.loading = 0, 0, 0, 0, nil, false
  C.stats.reads = 0
end

return C
