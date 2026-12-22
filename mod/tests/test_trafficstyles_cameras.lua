-- luajit mod/tests/test_trafficstyles_cameras.lua  (traffic driver styles: real speed cameras, read offline from CSV files)
package.path = (((arg and arg[0]) or ''):match('^(.*)[/\\]') or '.') .. '/../beamng_earth/lua/ge/extensions/?.lua;' .. package.path

local passed, failed = 0, 0
local function check(name, ok, info)
  if ok then passed = passed + 1 else failed = failed + 1 print('FAIL ' .. name .. (info and (': ' .. tostring(info)) or '')) end
end

local C = require('beamngEarth/trafficstyles/cameras')

-- offline only: no network code left in the module, no HTTP client shipped
check('offline: no request functions', C.query == nil and C.js == nil and C.onAnswer == nil and C.downloadUrl == nil
  and C.downloadPage == nil and C._setExec == nil and C._setSocket == nil and C.ONLINE == nil and C.OVERPASS == nil)
check('offline: no HTTP module', not pcall(require, 'beamngEarth/trafficstyles/http'))

-- tiles
local t = C.tilesNear(56.25, 48.23, 3000)
check('tiles near: the player\'s and its neighbours within 3 km', #t >= 1 and #t <= 4, #t)
local hasOwn = false
for _, x in ipairs(t) do if x[1] == 562 and x[2] == 482 then hasOwn = true end end
check('tiles near: includes its own tile', hasOwn)
check('tiles near: one tile in the middle of one', #C.tilesNear(56.25, 48.25, 1000) == 1)

-- parsing
local a = C.parseLine('56.1\t48.2\t60\t90')
check('line: a camera, maxspeed in m/s, direction', a and a.lat == 56.1 and a.lon == 48.2 and math.abs(a.ms - 60 / 3.6) < 1e-9 and a.dir == 90)
check('line: no maxspeed', C.parseLine('56.1\t48.2\t\t').ms == nil)
check('line: RU:rural read as 90 km/h', math.abs(C.parseLine('56.1\t48.2\tRU:rural\t').ms * 3.6 - 90) < 1e-6)
check('line: silly maxspeed dropped', C.parseLine('56.1\t48.2\t500\t').ms == nil)
check('line: not a camera (header, blank, out of range, commas)', C.parseLine('@lat\t@lon\tmaxspeed') == nil
  and C.parseLine('') == nil and C.parseLine('91\t0\t60') == nil and C.parseLine('56.1,48.2,60') == nil and C.parseLine(nil) == nil)
local list, cut = C.parseCsv('@lat\t@lon\n56.1\t48.2\t60\t\r\nbad\n56.2\t48.3\t\t\n')
check('csv: the cameras, the rest left out', #list == 2 and not cut, #list)
list, cut = C.parseCsv('1\t1\n2\t2\n3\t3\n', 2)
check('csv: at most maxRows, cut short told', #list == 2 and cut)

-- the camera ahead of a car
local cams = { { x = 200, y = 0, ms = 60 / 3.6, key = 'a' }, { x = 100, y = 80, key = 'b' }, { x = -50, y = 0, key = 'c' } }
local cam, d = C.ahead(cams, 0, 0, 1, 0, 300)
check('ahead: the one on the car\'s way', cam and cam.key == 'a' and d == 200)
check('ahead: out of look', C.ahead(cams, 0, 0, 1, 0, 150) == nil)
check('ahead: a camera off to the side is not the car\'s', C.ahead({ cams[2] }, 0, 0, 1, 0, 300) == nil)
local cp, dp = C.ahead(cams, 210, 0, 1, 0, 300)
check('ahead: still at it just past it', cp and cp.key == 'a' and dp == -10)
check('ahead: well past it', C.ahead({ cams[1] }, 240, 0, 1, 0, 300) == nil)
check('ahead: the one behind is not', C.ahead({ cams[3] }, 0, 0, 1, 0, 300) == nil)
-- the cap there
check('cap: normal +9 over the camera\'s limit', math.abs(C.capAt('normal', 60 / 3.6, 90 / 3.6) * 3.6 - 69) < 1e-6)
check('cap: reckless +15, road limit when the camera has none', math.abs(C.capAt('reckless', nil, 90 / 3.6) * 3.6 - 105) < 1e-6)
check('cap: calm at the limit', math.abs(C.capAt('calm', 60 / 3.6, 90 / 3.6) * 3.6 - 60) < 1e-6)
check('cap: nothing known', C.capAt('normal', nil, nil) == nil)

-- the files (a stand-in for the game's file system) and BeamNG.Earth's api (1 degree = 111320 m)
local lat0, lon0 = 56.25, 48.25
local camLon = lon0 + 300 / (111320 * math.cos(math.rad(lat0)))
local api = { pose = function() return { lat = lat0, lon = lon0 } end,
  toGame = function(lat, lon) return (lon - lon0) * 111320 * math.cos(math.rad(lat0)), (lat - lat0) * 111320, 0 end,
  rebasing = function() return false end }
local DATA = C.DATA_DIR .. 'cameras_ru.csv'
local files, sizes, reads = {}, {}, {}
local got, opened, closed = {}, 0, 0          -- bytes handed out per path; handles opened, closed
local function lister(dir)
  local out = {}
  for p in pairs(files) do if p:sub(1, #dir) == dir and not p:sub(#dir + 1):find('/') then out[#out + 1] = p end end
  return out
end
-- a file handle over files[p] that counts the bytes it hands out (read(self, n), close(self))
local function opener(p)
  reads[#reads + 1] = p
  local text = files[p]
  if not text then return nil end
  opened = opened + 1
  got[p] = 0
  local h = C._textFile(text)
  return { read = function(_, n)
    local s = h:read(n)
    if s then got[p] = got[p] + #s end
    return s
  end, close = function() closed = closed + 1 end }
end
local function setFiles()
  C._setFiles(opener, lister, function(p) return sizes[p] end)
end
local function reset()
  C._reset()
  files, sizes, reads, got, opened, closed = {}, {}, {}, {}, 0, 0
  C.BATCH_LINES, C.MAX_USER_FILES, C.MAX_FILE_BYTES, C.MAX_ROWS = 2000, 8, 8 * 1024 * 1024, 200000
  C.CHUNK_BYTES, C.BATCH_BYTES, C.MAX_LINE_BYTES = 64 * 1024, 256 * 1024, 512
  C.INDEX_BATCH, C.MAX_TILE_ROWS = 2000, 1000
  lat0, lon0 = 56.25, 48.25
  setFiles()
end
local function loadAll(api_)
  for _ = 1, 1000 do
    C.update(3, api_)
    if not C.stats.loading then return end
  end
end

-- the shipped data: read on the first frames, the cameras near the player in game coordinates
reset()
files[DATA] = string.format('%.7f\t%.7f\tRU:rural\t\n%.7f\t%.7f\t\t\n10.0\t10.0\t60\t\n', lat0, camLon, lat0 + 0.001, lon0)
C.update(0.1, api)
check('shipped: read', C.stats.bundled == 3 and C.stats.files == 1 and not C.stats.loading, C.stats.bundled)
check('shipped: the cameras near the player', #C.near() == 2, #C.near())
local near300
for _, k in ipairs(C.near()) do if k.ms then near300 = k end end
check('shipped: in game coordinates, its limit', near300 and math.abs(near300.x - 300) < 1 and math.abs(near300.y) < 1
  and math.abs(near300.ms * 3.6 - 90) < 1e-6)
check('shipped: read once', #reads == 1)
C.update(3, api)
check('shipped: not read again each frame', #reads == 1)

-- only the tiles round the player are held
local before = 0
for _ in pairs(C.tiles()) do before = before + 1 end
check('tiles: the player\'s neighbourhood only', before >= 1 and before <= 9 and C.tiles()['562_482'] ~= nil, before)
lat0, lon0 = 50.05, 30.05
C.update(3, api)
check('tiles: the ones left behind dropped', C.tiles()['562_482'] == nil and C.tiles()['500_300'] ~= nil)
check('tiles: no cameras there', #C.near() == 0)
lat0, lon0 = 56.25, 48.25
C.update(3, api)
check('tiles: back again, from the data in memory (no reading)', #C.near() == 2 and #reads == 1)

-- the player told once
local told = {}
C.warnPlayer(0, 0, 1, 0, function(s) told[#told + 1] = s end)
C.warnPlayer(10, 0, 1, 0, function(s) told[#told + 1] = s end)
check('player warned once of the camera ahead', #told == 1 and told[1]:find('300') and told[1]:find('90'), told[1])
C.warnPlayer(0, 0, -1, 0, function(s) told[#told + 1] = s end)
check('not for one behind', #told == 1)

-- bounded batches: BATCH_LINES lines a frame; nothing in use until the reading is complete
reset()
C.BATCH_LINES = 2
files[DATA] = string.format('%.7f\t%.7f\t60\t\n', lat0, camLon):rep(5)
C.update(3, api)
check('batches: not complete after one frame', C.stats.loading and #C.near() == 0 and C.stats.bundled == 0)
C.update(3, api)
check('batches: still reading', C.stats.loading)
C.update(3, api)
check('batches: complete on the third frame (5 lines, 2 a frame)', not C.stats.loading and C.stats.bundled == 5 and #C.near() == 5,
  C.stats.bundled)

-- the user's folder, read again by C.reload: the data in use stays until the new reading is complete
reset()
files[DATA] = string.format('%.7f\t%.7f\t60\t\n', lat0, camLon)
loadAll(api)
files[C.USER_DIR .. 'interpreter'] = string.format('%.7f\t%.7f\t50\t\n', lat0 + 0.001, lon0)   -- (any name)
C.update(3, api)
check('reload: nothing new before a reload', #C.near() == 1 and C.stats.bundled == 1)
C.BATCH_LINES = 1
C.reload()
C.update(3, api)
check('reload: the old data in use while reading', C.stats.loading and #C.near() == 1)
loadAll(api)
check('reload: the user\'s file read, swapped in when complete', C.stats.bundled == 2 and C.stats.files == 2 and #C.near() == 2)

-- an invalid user file is left out; the rest still read
reset()
files[DATA] = string.format('%.7f\t%.7f\t60\t\n', lat0, camLon)
files[C.USER_DIR .. 'a_page.html'] = '<!doctype html><p>busy</p>'
loadAll(api)
check('invalid: a file with no cameras left out', C.stats.bundled == 1 and C.stats.files == 1 and C.stats.skipped == 1
  and C.stats.lastSkip:find('a_page.html: no cameras', 1, true), C.stats.lastSkip)
-- an unreadable one
reset()
files[DATA] = string.format('%.7f\t%.7f\t60\t\n', lat0, camLon)
C._setFiles(function(p) if p:find('broken') then error('open error') end return opener(p) end, function(dir)
  if dir == C.USER_DIR then return { C.USER_DIR .. 'broken.csv' } end
  return { DATA }
end)
loadAll(api)
check('invalid: an unreadable file left out', C.stats.bundled == 1 and C.stats.skipped == 1 and C.stats.lastSkip:find('unreadable'))
-- one whose read fails halfway: left out whole, closed
reset()
files[DATA] = string.format('%.7f\t%.7f\t60\t\n', lat0, camLon)
files[C.USER_DIR .. 'flaky.csv'] = string.format('%.7f\t%.7f\t60\t\n', lat0, lon0):rep(50)
C.CHUNK_BYTES = 64
C._setFiles(function(p)
  local h = opener(p)
  if not p:find('flaky') then return h end
  local n = 0
  return { read = function(self, k) n = n + 1 if n > 2 then error('disk error') end return h:read(k) end, close = h.close }
end, lister)
loadAll(api)
check('invalid: a read failing halfway leaves the file out whole', C.stats.bundled == 1 and C.stats.skipped == 1
  and C.stats.lastSkip:find('flaky.csv: unreadable', 1, true) and opened == 2 and closed == 2, tostring(C.stats.lastSkip))

-- caps: files, bytes, rows
reset()
files[DATA] = string.format('%.7f\t%.7f\t60\t\n', lat0, camLon)
for i = 1, 10 do files[string.format('%sf%02d.csv', C.USER_DIR, i)] = string.format('%.7f\t%.7f\t60\t\n', lat0, lon0 + i * 1e-4) end
loadAll(api)
check('cap: at most MAX_USER_FILES of the user\'s', C.stats.files == 1 + 8 and C.stats.skipped == 2 and C.stats.bundled == 9,
  C.stats.files .. ' ' .. C.stats.skipped)
check('cap: the ones over it not even read', #reads == 9, #reads)

reset()
C.MAX_FILE_BYTES = 100
files[DATA] = string.format('%.7f\t%.7f\t60\t\n', lat0, camLon)
files[C.USER_DIR .. 'big_by_size.csv'] = string.format('%.7f\t%.7f\t60\t\n', lat0, camLon)
sizes[C.USER_DIR .. 'big_by_size.csv'] = 101
files[C.USER_DIR .. 'big_by_text.csv'] = string.format('%.7f\t%.7f\t60\t\n', lat0, camLon):rep(10)
loadAll(api)
check('cap: a file over MAX_FILE_BYTES (its size) left out, not read', C.stats.bundled == 1 and C.stats.skipped == 2)
local readBig = false
for _, p in ipairs(reads) do if p:find('big_by_size') then readBig = true end end
check('cap: ... the one known too big by its size not even opened', not readBig)
check('cap: ... one of unknown size read no further than MAX_FILE_BYTES + 1 bytes', got[C.USER_DIR .. 'big_by_text.csv'] == 101,
  got[C.USER_DIR .. 'big_by_text.csv'])
check('cap: ... and closed', opened == closed and opened == 2, opened .. ' ' .. closed)

-- the 8 MB cap itself: a huge file of unknown size is never read past it, in pieces over several frames
reset()
C.MAX_FILE_BYTES, C.CHUNK_BYTES, C.BATCH_BYTES, C.MAX_ROWS = 8 * 1024 * 1024, 64 * 1024, 256 * 1024, 1e7
files[DATA] = string.format('%.7f\t%.7f\t60\t\n', lat0, camLon)
files[C.USER_DIR .. 'huge.csv'] = string.format('%.7f\t%.7f\t60\t\n', lat0, lon0):rep(math.ceil(9 * 1024 * 1024 / 24))
local frames = 0
for _ = 1, 1000 do
  frames = frames + 1
  C.update(3, api)
  if not C.stats.loading then break end
end
check('cap: a 9 MB file of unknown size left out, read no further than 8 MB + 1 byte',
  got[C.USER_DIR .. 'huge.csv'] == 8 * 1024 * 1024 + 1 and C.stats.bundled == 1 and C.stats.lastSkip:find('huge.csv: over', 1, true),
  tostring(got[C.USER_DIR .. 'huge.csv']) .. ' ' .. tostring(C.stats.lastSkip))
check('cap: ... over many frames (at most BATCH_BYTES a frame)', frames >= 32, frames)

-- streamed: CHUNK_BYTES a read, BATCH_BYTES a frame; lines split across pieces are whole again
reset()
C.CHUNK_BYTES, C.BATCH_BYTES = 7, 7
local line = string.format('%.7f\t%.7f\t60\t\n', lat0, camLon)
files[DATA] = line:rep(3)
C.update(3, api)
check('streamed: one piece a frame, nothing in use yet', C.stats.loading and got[DATA] == 7 and C.stats.bundled == 0, got[DATA])
loadAll(api)
check('streamed: lines split across pieces read whole', C.stats.bundled == 3 and opened == 1 and closed == 1, C.stats.bundled)

-- a last line with no line end; CRLF line ends; an overlong line dropped, the next one still read
reset()
C.CHUNK_BYTES, C.MAX_LINE_BYTES = 16, 40
files[DATA] = string.format('%.7f\t%.7f\t60\t\r\n', lat0, camLon) .. ('x'):rep(500) .. string.format('%.7f\t%.7f\t60\t\n', lat0, lon0)
  .. string.format('%.7f\t%.7f\t70\t', lat0, lon0 + 1e-4)
loadAll(api)
check('lines: CRLF, the last with no line end, an overlong one (and the camera glued to its end) left out',
  C.stats.bundled == 2, C.stats.bundled)

-- a reload while reading closes the file being read
reset()
C.CHUNK_BYTES, C.BATCH_BYTES = 8, 8
files[DATA] = line:rep(4)
C.update(3, api)
check('reload mid-file: reading', C.stats.loading and opened == 1 and closed == 0)
C.reload()
check('reload mid-file: the old handle closed', closed == 1)
loadAll(api)
check('reload mid-file: read again whole', C.stats.bundled == 4 and opened == 2 and closed == 2, C.stats.bundled)

-- the game's own opener: io.open (a real file), and with no io.open readFile only for a file of known size within the cap
reset()
local tmp = os.tmpname()
local fh = assert(io.open(tmp, 'wb'))
fh:write(line:rep(3))
fh:close()
local realSize = #line * 3
C._setFiles(nil, function(dir) return dir == C.DATA_DIR and { tmp } or {} end)
loadAll(api)
check('game opener: a real file read through io.open', C.stats.bundled == 3, C.stats.bundled)
C.MAX_FILE_BYTES = realSize - 1
C.reload()
loadAll(api)
check('game opener: a real file over the cap left out', C.stats.bundled == 0 and C.stats.lastSkip:find('over', 1, true),
  tostring(C.stats.lastSkip))
C.MAX_FILE_BYTES = 8 * 1024 * 1024
local savedOpen, savedRead = io.open, readFile
local wholeReads = 0
readFile = function(p) wholeReads = wholeReads + 1 local f = savedOpen(p, 'rb') local d = f:read('*a') f:close() return d end
io.open = nil
local okNoIo, errNoIo = pcall(function()
  C._setFiles(nil, function(dir) return dir == C.DATA_DIR and { tmp } or {} end)          -- (size not known)
  loadAll(api)
  check('no io.open, size unknown: not read whole, left out', C.stats.bundled == 0 and wholeReads == 0
    and C.stats.lastSkip:find('unreadable', 1, true), tostring(C.stats.lastSkip))
  C._setFiles(nil, function(dir) return dir == C.DATA_DIR and { tmp } or {} end, function() return realSize end)
  loadAll(api)
  check('no io.open, size known within the cap: read', C.stats.bundled == 3 and wholeReads == 1, C.stats.bundled)
end)
io.open, readFile = savedOpen, savedRead
os.remove(tmp)
check('no io.open: ran', okNoIo, errNoIo)
setFiles()

reset()
C.MAX_ROWS = 5
files[DATA] = string.format('%.7f\t%.7f\t60\t\n', lat0, camLon):rep(3)
files[C.USER_DIR .. 'more.csv'] = string.format('%.7f\t%.7f\t60\t\n', lat0, camLon):rep(3)
files[C.USER_DIR .. 'two.csv'] = string.format('%.7f\t%.7f\t60\t\n', lat0, camLon):rep(2)
loadAll(api)
check('cap: a file taking the total over MAX_ROWS left out whole, the others kept', C.stats.bundled == 5
  and C.stats.skipped == 1 and C.stats.lastSkip:find('more.csv', 1, true), C.stats.bundled .. ' ' .. tostring(C.stats.lastSkip))

-- a reading with everything left out: no cameras, nothing breaks
reset()
files[C.USER_DIR .. 'junk'] = 'nothing here'
loadAll(api)
check('nothing valid: no cameras, no error', C.stats.bundled == 0 and #C.near() == 0 and C.stats.skipped == 1)

-- no api (BeamNG.Earth not ready): the files still read, nothing worked out
reset()
files[DATA] = string.format('%.7f\t%.7f\t60\t\n', lat0, camLon)
C.update(0.1, nil)
check('no api: read, no near cameras', C.stats.bundled == 1 and #C.near() == 0)

-- (review of PR #1620) a file's cameras go into their tiles a batch a frame, at most MAX_TILE_ROWS a tile
reset()
C.INDEX_BATCH = 2
files[DATA] = string.format('%.7f\t%.7f\t60\t\n', lat0, camLon):rep(5)
C.update(3, api)
check('index: the file read, 2 of its 5 cameras in their tiles, not in use yet', C.stats.loading and C.stats.bundled == 0)
C.update(3, api)
check('index: 4 in, still not in use', C.stats.loading and #C.near() == 0)
C.update(3, api)
check('index: complete on the third frame, all 5 in use', not C.stats.loading and C.stats.bundled == 5 and #C.near() == 5,
  C.stats.bundled)
reset()
C.MAX_TILE_ROWS = 3
files[DATA] = string.format('%.7f\t%.7f\t60\t\n', lat0, camLon):rep(5) .. string.format('%.7f\t%.7f\t60\t\n', lat0 + 1, camLon)
loadAll(api)
check('tile cap: 3 of the 5 in one tile kept, the one elsewhere too, 2 counted out', C.stats.bundled == 4
  and C.stats.tileCapped == 2 and #C.near() == 3, C.stats.bundled .. ' ' .. tostring(C.stats.tileCapped))
reset()

print(string.format('%d passed, %d failed', passed, failed))
os.exit(failed == 0 and 0 or 1)
