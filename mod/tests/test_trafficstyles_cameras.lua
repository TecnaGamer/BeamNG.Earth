-- luajit mod/tests/test_trafficstyles_cameras.lua  (traffic driver styles, trafficstyles.lua: ported from the add-on's tests)
-- lua tests/test_cameras.lua (from the project folder): real speed cameras.
package.path = (((arg and arg[0]) or ''):match('^(.*)[/\\]') or '.') .. '/../beamng_earth/lua/ge/extensions/?.lua;' .. package.path

local passed, failed = 0, 0
local function check(name, ok, info)
  if ok then passed = passed + 1 else failed = failed + 1 print('FAIL ' .. name .. (info and (': ' .. tostring(info)) or '')) end
end
local files = {}
function jsonReadFile(p) return files[p] end
function jsonWriteFile(p, t) files[p] = t return true end

local C = require('beamngEarth/trafficstyles/cameras')
local H = require('beamngEarth/trafficstyles/http')
C._setSocket(false)                 -- (no plain HTTP here: the browser way first; the HTTP way tested below)
C.ONLINE = true                     -- (the online ways tested first; the shipped data below)
C._setFiles(function() return nil end, function() return {} end)

-- tiles
local t = C.tilesNear(56.25, 48.23, 3000)
check('tiles near: the player\'s and its neighbours within 3 km', #t >= 1 and #t <= 4, #t)
local hasOwn = false
for _, x in ipairs(t) do if x[1] == 562 and x[2] == 482 then hasOwn = true end end
check('tiles near: includes its own tile', hasOwn)
check('tiles near: one tile in the middle of one', #C.tilesNear(56.25, 48.25, 1000) == 1)
check('query', C.query(562, 482) == '[out:json][timeout:25];node[highway=speed_camera](56.2000,48.2000,56.3000,48.3000);out body;',
  C.query(562, 482))
local js = C.js(7, 562, 482)
check('js: id, query, every source, back to Lua', js:find('var id=7;', 1, true) and js:find('node[highway=speed_camera]', 1, true)
  and js:find('maps.mail.ru', 1, true) and js:find('overpass-api.de', 1, true) and js:find('beamngEarth_trafficstyles.', 1, true)
  and js:find('serializeToLua', 1, true))

-- parsing the answer
local src, list = C.parse('https://x|56.1,48.2,60,90;56.2,48.3,,;bad;91,0,60,;56.3,48.4,500,')
check('parse: source', src == 'https://x')
check('parse: cameras, bad ones dropped', #list == 3, #list)
check('parse: maxspeed in m/s, none when missing or silly', math.abs(list[1].ms - 60 / 3.6) < 1e-9 and list[1].dir == 90
  and list[2].ms == nil and list[3].ms == nil)
check('parse: an empty answer', select(2, C.parse('https://x|'))[1] == nil)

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

-- fetching, caching and the cameras near the player (a stand-in for BeamNG.Earth's api: 1 degree = 111320 m)
local lat0, lon0 = 56.25, 48.25
local api = { pose = function() return { lat = lat0, lon = lon0 } end,
  toGame = function(lat, lon) return (lon - lon0) * 111320 * math.cos(math.rad(lat0)), (lat - lat0) * 111320, 0 end,
  rebasing = function() return false end }
local asked = {}
C._setExec(function(s) asked[#asked + 1] = s return true end)
C._reset()
C.update(0.1, api)
check('the player\'s tile asked for', #asked == 1 and asked[1]:find('56.2000,48.2000', 1, true), #asked)
C.update(3, api)
check('one request at a time', #asked == 1)
local id = tonumber(asked[1]:match('var id=(%d+);'))
local camLon = lon0 + 300 / (111320 * math.cos(math.rad(lat0)))
C.onAnswer(id, 'https://maps.mail.ru/x|' .. string.format('%.6f,%.6f,60,', lat0, camLon))
check('answer kept and cached', C.tiles()['562_482'].state == 'loaded' and files['trafficDriverStyles/cameras/562_482.json'] ~= nil)
C.update(3, api)
local near = C.near()
check('the camera near the player in game coordinates', #near == 1 and math.abs(near[1].x - 300) < 1 and math.abs(near[1].y) < 1,
  near[1] and (near[1].x .. ' ' .. near[1].y))
-- a failed request: asked again after RETRY_S
C._reset()
asked = {}
files = {}
lat0, lon0 = 56.35, 48.35
C.update(0.1, api)
local id2 = tonumber(asked[1]:match('var id=(%d+);'))
C.onFailed(id2, 'HTTP 502')
C.update(3, api)
check('a failed tile not asked again at once', #asked == 1 and C.stats.lastError:find('HTTP 502', 1, true)
  and C.stats.lastError:find('no LuaSocket', 1, true), C.stats.lastError)
C.update(C.RETRY_S, api)
check('... but after RETRY_S', #asked == 2)
-- an answer that never comes: given up after TIMEOUT_S
C.update(C.TIMEOUT_S + 1, api)
check('timed out', C.tiles()['563_483'].state == 'failed' or #asked == 3)
-- from the cache: not asked again
C._reset()
asked = {}
files['trafficDriverStyles/cameras/563_483.json'] = { time = os.time(), list = { { lat = 56.35, lon = 48.351 } } }
C.update(0.1, api)
check('from the cache, no request', #asked == 0 and #C.near() == 1)
files['trafficDriverStyles/cameras/563_483.json'] = { time = os.time() - 40 * 86400, list = {} }
C._reset()
C.update(0.1, api)
check('an old cache is asked anew', #asked == 1)

-- the player told once
C._reset()
asked = {}
files = {}
lat0, lon0 = 56.25, 48.25
C.update(0.1, api)
C.onAnswer(tonumber(asked[1]:match('var id=(%d+);')), 'x|' .. string.format('%.6f,%.6f,60,', lat0, camLon))
C.update(3, api)
local told = {}
C.warnPlayer(0, 0, 1, 0, function(s) told[#told + 1] = s end)
C.warnPlayer(10, 0, 1, 0, function(s) told[#told + 1] = s end)
check('player warned once of the camera ahead', #told == 1 and told[1]:find('300') and told[1]:find('60'), told[1])
C.warnPlayer(0, 0, -1, 0, function(s) told[#told + 1] = s end)
check('not for one behind', #told == 1)

-- the plain-HTTP way: a stand-in socket answering in pieces
check('csv query', C.queryCsv(562, 482):find('[out:csv(::lat,::lon,maxspeed,direction;false)]', 1, true))
local csv = C.parseCsv('56.2500000\t48.2527000\t60\t\n56.26\t48.26\t\t\n56.27\t48.27\t30 mph\t180\nbad\n')
check('csv parse', #csv == 3 and math.abs(csv[1].ms * 3.6 - 60) < 1e-9 and csv[2].ms == nil
  and math.abs(csv[3].ms * 3.6 - 48.27) < 0.01 and csv[3].dir == 180, #csv)
check('http: request bytes', H.requestBytes('POST', 'h.org', '/api', 'data=x'):find('^POST /api HTTP/1.0\r\nHost: h.org\r\n')
  and H.requestBytes('POST', 'h.org', '/api', 'data=x'):find('Content%-Length: 6\r\n'))
check('http: parse, chunked', select(2, H.parse('HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n3\r\nabc\r\n2\r\nde\r\n0\r\n\r\n')) == 'abcde')
check('http: parse status', H.parse('HTTP/1.1 504 Gateway Timeout\r\n\r\n') == 504)
check('http: urlencode', H.urlencode('a b[c]') == 'a%20b%5Bc%5D')

local function fakeSocket(answer, opts)
  opts = opts or {}
  local lib = { sent = {} }
  function lib.tcp()
    local s = { pieces = {}, n = 0 }
    for i = 1, #answer, 50 do s.pieces[#s.pieces + 1] = answer:sub(i, i + 49) end
    function s:settimeout() end
    function s:connect(host) lib.host = host if opts.refuse then return nil, 'connection refused' end return nil, 'timeout' end
    function s:send(data, i) lib.sent[#lib.sent + 1] = data:sub(i or 1) return #data end
    function s:receive()
      s.n = s.n + 1
      if s.n % 2 == 1 then return nil, 'timeout', '' end
      local p = table.remove(s.pieces, 1)
      if p then return nil, 'timeout', p end
      return nil, 'closed', ''
    end
    function s:close() end
    return s
  end
  function lib.select(_, w) return {}, w end
  return lib
end
C._reset()
asked = {}
files = {}
local okAnswer = 'HTTP/1.1 200 OK\r\nContent-Type: text/csv\r\n\r\n' .. string.format('%.7f\t%.7f\t60\t\n', lat0, camLon)
local fs = fakeSocket(okAnswer)
C._setSocket(fs)
C.update(0.1, api)
for _ = 1, 40 do C.update(0.05, api) end
check('http: asked the first plain-HTTP source, not the browser', fs.host == 'overpass.openstreetmap.fr' and #asked == 0, fs.host)
check('http: the request carries the CSV query', fs.sent[1] and fs.sent[1]:find('out%%3Acsv'), fs.sent[1] and fs.sent[1]:sub(1, 60))
check('http: tile loaded from it', C.tiles()['562_482'] and C.tiles()['562_482'].state == 'loaded'
  and C.stats.lastSource == 'http://overpass.openstreetmap.fr', C.stats.lastSource)
C.update(3, api)
check('http: the camera near', #C.near() == 1)
-- the first source answers 504: the second asked, then (both failing) the browser
C._reset()
asked = {}
files = {}
local bad = fakeSocket('HTTP/1.1 504 Gateway Timeout\r\n\r\n')
C._setSocket(bad)
C.update(0.1, api)
for _ = 1, 80 do C.update(0.05, api) end
check('http: both plain sources failed, the browser asked', bad.host == 'overpass-api.de' and #asked == 1, tostring(bad.host) .. ' ' .. #asked)
-- connection refused at once: on to the next
C._reset()
asked = {}
local refused = fakeSocket('', { refuse = true })
C._setSocket(refused)
C.update(0.1, api)
check('http: refused, straight to the browser', #asked == 1)

-- the shipped data (offline): CSV files into the tiles, no requests at all
C.ONLINE = false
local shipped = {
  ['/lua/ge/extensions/beamngEarth/trafficstyles/data/cameras_ru.csv'] =
    string.format('%.7f\t%.7f\tRU:rural\t\n%.7f\t%.7f\t\t\n10.0\t10.0\t60\t\n', lat0, camLon, lat0 + 0.001, lon0),
}
C._setFiles(function(p) return shipped[p] end, function(dir)
  local out = {}
  for p in pairs(shipped) do if p:sub(1, #dir) == dir then out[#out + 1] = p end end
  return out
end)
C._reset()
C._setSocket(fakeSocket(okAnswer))
asked = {}
lat0, lon0 = 56.25, 48.25
C.update(0.1, api)
check('shipped: loaded once', C.stats.bundled == 3, C.stats.bundled)
check('shipped: no request', #asked == 0)
check('shipped: the cameras near the player', #C.near() == 2, #C.near())
local rural
for _, k in ipairs(C.near()) do if k.ms then rural = k.ms end end
check('shipped: RU:rural read as 90 km/h', rural and math.abs(rural * 3.6 - 90) < 1e-6)
-- a tile with no shipped cameras: empty, still no request
lat0, lon0 = 50.05, 30.05
C.update(3, api)
check('offline: a tile without data is empty, not asked', #C.near() == 0 and #asked == 0)

-- the user's folder: any file (a browser may save without .csv), read again by C.reload
local seenPattern
C._setFiles(function(p) return shipped[p] end, function(dir, pattern)
  if dir == C.USER_DIR then seenPattern = 'user' end
  local out = {}
  for p in pairs(shipped) do if p:sub(1, #dir) == dir then out[#out + 1] = p end end
  return out
end)
shipped[C.USER_DIR .. 'interpreter'] = string.format('%.7f\t%.7f\t50\t\n', 50.051, 30.051)
C.update(0.1, api)
check('reload: nothing new before a reload', #C.near() == 0, #C.near())
C.reload()
C.update(0.1, api)
check('reload: the downloaded file is read', C.stats.bundled == 4 and #C.near() == 1, C.stats.bundled, #C.near())
check('reload: the user folder is listed', seenPattern == 'user')

-- the download link: only the country code goes out, encoded; bad codes give nothing
local url = C.downloadUrl('de')
check('download: overpass url', url and url:sub(1, #C.OVERPASS[1] + 6) == C.OVERPASS[1] .. '?data=')
check('download: not the white-listed-only server', url and not url:find('openstreetmap.fr', 1, true))
check('download: another server', (C.downloadUrl('de', C.OVERPASS[2]) or ''):sub(1, #C.OVERPASS[2]) == C.OVERPASS[2])
local page = C.downloadPage('de', 'C:/Users/x/cameras')
check('page: html', page and page:sub(1, 15) == '<!doctype html>')
local nLinks = 0
for _ in (page or ''):gmatch('<li><a href=') do nLinks = nLinks + 1 end
check('page: a link per server', nLinks == #C.OVERPASS, nLinks)
check('page: every server tried', page and select(2, page:gsub('"https://[^"]+%?data=', '')) == #C.OVERPASS * 2)
check('page: saves cameras_DE.csv', page and page:find('cameras_"+CC+".csv', 1, true) and page:find('CC="DE"', 1, true))
check('page: the folder named', page and page:find('C:/Users/x/cameras', 1, true) ~= nil)
check('page: bad code refused', C.downloadPage('xyz') == nil and C.downloadPage(nil) == nil)
check('download: the country in the query', url and url:find('%%22DE%%22', 1) ~= nil, url)
check('download: speed cameras asked', url and url:find('speed_camera', 1, true) ~= nil)
check('download: no raw spaces or quotes', url and not url:find('[ "%[%]]'))
check('download: bad codes refused', C.downloadUrl('D') == nil and C.downloadUrl('DE1') == nil
  and C.downloadUrl(nil) == nil and C.downloadUrl('1A') == nil)

print(string.format('%d passed, %d failed', passed, failed))
os.exit(failed == 0 and 0 or 1)
