-- Traffic Driver Styles: real speed cameras (OpenStreetMap highway=speed_camera), fetched on their own round the
-- player, kept in the user folder, so traffic slows for them and the player is told of one ahead.
--
-- The game's Lua has HTTP but no HTTPS. First the OpenStreetMap servers that still answer plain HTTP (HTTP_SOURCES,
-- the whole planet: overpass.openstreetmap.fr), read without blocking the game (http.lua); else the HTTPS ones
-- through the game's UI browser (be:executeJS -> fetch -> bngApi.engineLua back to onCameras), which in game
-- 2026-11-29 refused every source within ~2 s. Tiles of TILE_DEG; the ones within NEED_M of the player are asked for
-- one at a time; a tile is kept CACHE_DAYS (trafficDriverStyles/cameras/<tile>.json). Positions are latitude /
-- longitude; the game's x, y come from BeamNG.Earth's api.toGame (they change when its world's origin moves: worked
-- out again every NEAR_S).
local C = {}

local HTTP = require('beamngEarth/trafficstyles/http')
C.HTTP_SOURCES = {
  { host = 'overpass.openstreetmap.fr', path = '/api/interpreter' },
  { host = 'overpass-api.de', path = '/api/interpreter' },
}

C.TILE_DEG = 0.1
C.NEED_M = 3000          -- the tiles any part of which is this close to the player are wanted
C.NEAR_M = 2000          -- cameras this close to the player are worked out in game coordinates ...
C.NEAR_S = 2             -- ... this often
C.CACHE_DAYS = 30
C.RETRY_S = 90           -- a tile whose request failed is asked again after this long
C.TIMEOUT_S = 150        -- a request (every source in turn) with no answer in this long counts as failed
C.SOURCES = {
  'https://maps.mail.ru/osm/tools/overpass/api/interpreter',
  'https://overpass-api.de/api/interpreter',
  'https://overpass.kumi.systems/api/interpreter',
  'https://overpass.private.coffee/api/interpreter',
}
C.DIR = 'trafficDriverStyles/cameras'
-- The data shipped with the mod (tools/update_cameras.ps1: a country's cameras, CSV) and the user's own CSVs: the
-- game's Lua cannot reach the internet (in game 2026-11-29: "connect restricted"; the UI browser: "Failed to fetch"),
-- so ONLINE is off and the tiles come from these files only.
C.DATA_DIRS = { '/lua/ge/extensions/beamngEarth/trafficstyles/data/', '/trafficDriverStyles/cameras/' }
C.ONLINE = false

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

local tiles = {}         -- key -> { state = 'loaded' | 'asked' | 'failed', at, list = { { lat, lon, ms, dir } } }
local near = {}          -- { { x, y, ms, key } } in game coordinates, round the player
local nearAt = -1e9
local asking = nil       -- { id, key, at }
local reqId = 0
local warned = {}        -- camera key -> true (told the player)
local clock = 0
C.stats = { asked = 0, loaded = 0, failed = 0, cameras = 0, lastError = nil, lastSource = nil }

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

-- Pure: the Overpass query for a tile.
function C.query(ty, tx)
  local s, w = ty * C.TILE_DEG, tx * C.TILE_DEG
  return string.format('[out:json][timeout:25];node[highway=speed_camera](%.4f,%.4f,%.4f,%.4f);out body;',
    s, w, s + C.TILE_DEG, w + C.TILE_DEG)
end

-- Pure: the same as CSV (tab-separated lat, lon, maxspeed, direction a line: small, for the plain-HTTP sources).
function C.queryCsv(ty, tx)
  local s, w = ty * C.TILE_DEG, tx * C.TILE_DEG
  return string.format('[out:csv(::lat,::lon,maxspeed,direction;false)][timeout:25];node[highway=speed_camera](%.4f,%.4f,%.4f,%.4f);out;',
    s, w, s + C.TILE_DEG, w + C.TILE_DEG)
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

-- Pure: a CSV answer -> { { lat, lon, ms, dir } }
function C.parseCsv(body)
  local list = {}
  for line in tostring(body or ''):gmatch('[^\r\n]+') do
    local a, b, c, d = line:match('^([^\t]*)\t([^\t]*)\t?([^\t]*)\t?([^\t]*)')
    local lat, lon = tonumber(a), tonumber(b)
    if lat and lon and math.abs(lat) <= 90 and math.abs(lon) <= 180 then
      list[#list + 1] = { lat = lat, lon = lon, ms = speedOf(c), dir = tonumber(d) }
    end
  end
  return list
end

-- Pure: the answer the UI sends back, "source|lat,lon,maxspeed,dir;..." -> source, { { lat, lon, ms, dir } }
function C.parse(s)
  if type(s) ~= 'string' then return nil, {} end
  local src, body = s:match('^([^|]*)|(.*)$')
  if not src then src, body = nil, s end
  local list = {}
  for item in body:gmatch('[^;]+') do
    local a, b, c, d = item:match('^([^,]*),([^,]*),([^,]*),?([^,]*)$')
    local lat, lon = tonumber(a), tonumber(b)
    if lat and lon and math.abs(lat) <= 90 and math.abs(lon) <= 180 then
      local kmh = tonumber(c)
      list[#list + 1] = { lat = lat, lon = lon, ms = (kmh and kmh > 0 and kmh < 200) and kmh / 3.6 or nil,
                          dir = tonumber(d) }
    end
  end
  return src, list
end

-- The JavaScript run in the UI browser for request id (Overpass over HTTPS, SOURCES in turn).
function C.js(id, ty, tx)
  local urls = {}
  for _, u in ipairs(C.SOURCES) do urls[#urls + 1] = '"' .. u .. '"' end
  return string.format([[(function(){var urls=[%s];var q="%s";var id=%d;
var errs=[];
function back(fn,s){try{bngApi.engineLua('if beamngEarth_trafficstyles then beamngEarth_trafficstyles.'+fn+'('+id+','+bngApi.serializeToLua(String(s))+') end')}catch(e){}}
function go(i){if(i>=urls.length){back('onCamerasFailed','browser: '+errs.join(' | '));return}
var ctl=(typeof AbortController!=='undefined')?new AbortController():null;var tm=setTimeout(function(){if(ctl)ctl.abort()},30000);
fetch(urls[i],{method:'POST',headers:{'Content-Type':'application/x-www-form-urlencoded'},body:'data='+encodeURIComponent(q),signal:ctl?ctl.signal:undefined})
.then(function(r){clearTimeout(tm);if(!r.ok)throw new Error('HTTP '+r.status);return r.json()})
.then(function(j){var out=[];(j.elements||[]).forEach(function(e){if(e.lat==null||e.lon==null)return;var t=e.tags||{};
var m=String(t.maxspeed||'');var ms=parseFloat(m);if(!isNaN(ms)&&/mph/.test(m))ms=ms*1.609;
var d=parseFloat(t.direction||t['camera:direction']);
out.push(e.lat.toFixed(6)+','+e.lon.toFixed(6)+','+(isNaN(ms)?'':Math.round(ms))+','+(isNaN(d)?'':Math.round(d)))});
back('onCameras',urls[i]+'|'+out.join(';'))})
.catch(function(e){clearTimeout(tm);errs.push(urls[i].split('/')[2]+': '+String(e&&e.message||e).substring(0,80));go(i+1)})}
go(0)})();]], table.concat(urls, ','), C.query(ty, tx), id)
end

------------------------------------------------------------------------------------------------------------------------
-- The cache

local function cachePath(key) return C.DIR .. '/' .. key .. '.json' end

local function readCache(key)
  if not jsonReadFile then return nil end
  local ok, t = pcall(jsonReadFile, cachePath(key))
  if not ok or type(t) ~= 'table' or type(t.list) ~= 'table' or not tonumber(t.time) then return nil end
  if os.time() - t.time > C.CACHE_DAYS * 86400 then return nil end
  return t.list
end

local function writeCache(key, list)
  if FS and FS.directoryCreate then pcall(FS.directoryCreate, FS, C.DIR, true) end
  if jsonWriteFile then pcall(jsonWriteFile, cachePath(key), { time = os.time(), list = list }, true) end
end

------------------------------------------------------------------------------------------------------------------------
-- Requests

local exec = function(js)       -- (tests replace it)
  if be and be.executeJS then be:executeJS(js) return true end
  return false
end
function C._setExec(fn) exec = fn end
local socketLib = nil           -- (LuaSocket; tests set a stand-in)
local function sockets()
  if socketLib == nil then
    local ok, s = pcall(require, 'socket')
    socketLib = ok and s or false
  end
  return socketLib or nil
end
function C._setSocket(s) socketLib = s end

local done, failed                -- (below)

-- The next way to ask for the asked tile: the plain-HTTP sources in turn, then the UI browser's HTTPS ones.
local function nextSource()
  local a = asking
  while a.src < #C.HTTP_SOURCES do
    a.src = a.src + 1
    local s = C.HTTP_SOURCES[a.src]
    local h, why = HTTP.start(sockets(), s.host, 80, 'POST', s.path, 'data=' .. HTTP.urlencode(C.queryCsv(a.ty, a.tx)), clock)
    if h then a.http, a.host = h, s.host return end
    a.errs[#a.errs + 1] = s.host .. ': ' .. tostring(why)
  end
  a.http = nil
  if a.browserTried then return failed(a.id, table.concat(a.errs, ' | ')) end
  a.browserTried = true
  if not exec(C.js(a.id, a.ty, a.tx)) then
    a.errs[#a.errs + 1] = 'browser: none'
    failed(a.id, table.concat(a.errs, ' | '))
  end
end

local function ask(ty, tx)
  local key = C.tileKey(ty, tx)
  reqId = reqId + 1
  asking = { id = reqId, key = key, ty = ty, tx = tx, at = clock, src = 0, errs = {} }
  tiles[key] = { state = 'asked', at = clock }
  C.stats.asked = C.stats.asked + 1
  nextSource()
end

function done(id, src, list)
  if not asking or asking.id ~= id then return end
  local key = asking.key
  if asking.http then HTTP.close(asking.http) end
  asking = nil
  tiles[key] = { state = 'loaded', at = clock, list = list }
  C.stats.loaded, C.stats.lastSource, C.stats.lastCount = C.stats.loaded + 1, src, #list
  writeCache(key, list)
  nearAt = -1e9
end

function failed(id, err)
  if not asking or asking.id ~= id then return end
  if asking.http then HTTP.close(asking.http) end
  tiles[asking.key] = { state = 'failed', at = clock }
  C.stats.failed, C.stats.lastError = C.stats.failed + 1, tostring(err)
  asking = nil
end

-- The UI browser's answer (the HTTPS way).
function C.onAnswer(id, data)
  if not asking or asking.id ~= id then return end
  local src, list = C.parse(data)
  done(id, src, list)
end

function C.onFailed(id, err)
  if not asking or asking.id ~= id then return end
  if asking.http == nil and asking.browserTried then
    asking.errs[#asking.errs + 1] = tostring(err)
    return failed(id, table.concat(asking.errs, ' | '))
  end
  failed(id, err)
end

-- The plain-HTTP request in flight, a step a frame.
local function stepHttp()
  local a = asking
  if not (a and a.http) then return end
  local r, status, body = HTTP.step(a.http, clock)
  if r == 'pending' then return end
  a.http = nil
  if r == 'done' and status == 200 then
    return done(a.id, 'http://' .. a.host, C.parseCsv(body))
  end
  a.errs[#a.errs + 1] = a.host .. ': ' .. (r == 'done' and ('HTTP ' .. tostring(status)) or tostring(status))
  nextSource()
end

------------------------------------------------------------------------------------------------------------------------
-- The shipped data: every CSV in DATA_DIRS, into the tiles (once, at the first update).

local bundled = nil      -- key -> list (the shipped cameras by tile), nil before loading
C.stats.bundled = 0

local fileReader = function(path)             -- (tests replace it)
  if readFile then return readFile(path) end
  return nil
end
C.USER_DIR = '/trafficDriverStyles/cameras/'
local fileLister = function(dir)
  if FS and FS.findFiles then
    -- (the user's folder: any file, a browser's download keeping whatever name it gave it; the lines not of a camera are
    -- left out by parseCsv)
    local ok, list = pcall(FS.findFiles, FS, dir, dir == C.USER_DIR and '*' or '*.csv', 0, false, false)
    if ok and type(list) == 'table' then return list end
  end
  return {}
end
function C._setFiles(reader, lister) fileReader, fileLister = reader, lister bundled = nil end

-- The files read again (the window's "Reload cameras", after a download moved into the folder).
function C.reload()
  bundled, tiles, near, nearAt = nil, {}, {}, -1e9
end

-- A country's cameras, downloaded in the player's browser (the game's own Lua cannot reach the internet, and the game
-- opens no site outside its own domain filter): the same Overpass query as tools/update_cameras.ps1, as GET links on
-- the public Overpass servers (overpass.openstreetmap.fr became white-listed only, a 403 for everyone). Only the
-- country code goes out. Pure: the URL | nil.
C.OVERPASS = {
  'https://overpass-api.de/api/interpreter',
  'https://overpass.kumi.systems/api/interpreter',
  'https://overpass.private.coffee/api/interpreter',
}
local function urlEncode(s)
  return (s:gsub('[^%w%-%._~]', function(ch) return string.format('%%%02X', string.byte(ch)) end))
end
local function countryCode(cc)
  if type(cc) ~= 'string' or not cc:upper():match('^[A-Z][A-Z]$') then return nil end
  return cc:upper()
end
function C.downloadQuery(cc)
  cc = countryCode(cc)
  if not cc then return nil end
  -- (a modest timeout and no maxsize: a busy server turns away the queries that ask for much)
  return '[out:csv(::lat,::lon,maxspeed,direction;false)][timeout:300];'
    .. 'area["ISO3166-1"="' .. cc .. '"][admin_level=2]->.a;node[highway=speed_camera](area.a);out;'
end
function C.downloadUrl(cc, server)
  local q = C.downloadQuery(cc)
  if not q then return nil end
  return (server or C.OVERPASS[1]) .. '?data=' .. urlEncode(q)
end

-- The page the window writes and opens: it tries the servers in turn, waits and tries again while they are busy, and
-- saves the answer as cameras_<CC>.csv through the browser (the servers answer any origin, CORS *). The plain links
-- under it are the fallback. Pure: the HTML | nil.
C.PAGE_WAIT_S = 240      -- (a server that holds the page longer is left for the next one; the query's own limit is 300 s)
function C.downloadPage(cc, folder)
  cc = countryCode(cc)
  if not cc then return nil end
  local urls, links = {}, {}
  for i, server in ipairs(C.OVERPASS) do
    local u = C.downloadUrl(cc, server)
    urls[#urls + 1] = '"' .. u .. '"'
    links[#links + 1] = string.format('<li><a href="%s">%s</a></li>', u, server:match('//([^/]+)') or server)
  end
  local where = folder and ('<code>' .. folder:gsub('&', '&amp;'):gsub('<', '&lt;') .. '</code>') or 'the cameras folder'
  return table.concat({
    '<!doctype html><html><head><meta charset="utf-8"><title>Speed cameras ', cc, '</title>',
    '<style>body{font:15px sans-serif;background:#16181c;color:#ddd;max-width:720px;margin:40px auto;padding:0 16px}',
    'a{color:#8cf}code{background:#2a2d33;padding:1px 5px;border-radius:3px}#st{font-size:18px;margin:18px 0}</style>',
    '</head><body><h2>Speed cameras: ', cc, '</h2><div id="st">Starting...</div>',
    '<p>When the file <b>cameras_', cc, '.csv</b> is saved, move it into ', where,
    ' and press <b>Reload</b> in the Traffic Driver Styles window.</p>',
    '<p>Only the country code is sent, to a public OpenStreetMap Overpass server.',
    ' If this page cannot do it, try a link by hand (the browser saves a file named <code>interpreter</code>):</p><ul>',
    table.concat(links), '</ul><script>',
    'var U=[', table.concat(urls, ','), '],CC="', cc, '",C_WAIT=', tostring(C.PAGE_WAIT_S), ',st=document.getElementById("st");',
    'function say(t){st.textContent=t}',
    'function save(text){var n=text.split("\\n").filter(function(l){return /^-?\\d/.test(l)}).length;',
    'var a=document.createElement("a");a.href=URL.createObjectURL(new Blob([text],{type:"text/csv"}));',
    'a.download="cameras_"+CC+".csv";document.body.appendChild(a);a.click();',
    'say("Done: "+n+" cameras saved as cameras_"+CC+".csv")}',
    'function go(i,tries,wait){var u=U[i%U.length],h=u.split("/")[2];',
    'say("Asking "+h+(tries?" (try "+(tries+1)+")":"")+"... a big country can take a few minutes");',
    'var ac=window.AbortController?new AbortController():null,tm=setTimeout(function(){if(ac)ac.abort()},C_WAIT*1000);',
    'fetch(u,ac?{signal:ac.signal}:{}).then(function(r){clearTimeout(tm);return r.text().then(function(t){',
    'if(r.ok&&!/^\\s*</.test(t))return save(t);throw new Error(r.status+" "+t.slice(0,80))})})',
    '.catch(function(e){clearTimeout(tm);if(e&&e.name=="AbortError")e=new Error("no answer in "+C_WAIT+" s");if(tries>=24){say("All servers are busy, try again later or use a link below. ("+e.message+")");return}',
    'var s=Math.min(wait,60);say(h+" is busy ("+e.message.split("\\n")[0]+"), next server in "+s+" s");',
    'setTimeout(function(){go(i+1,tries+1,(i+1)%U.length?wait:wait*2)},s*1000)})}',
    'go(0,0,5)</script></body></html>',
  })
end

function C.loadBundled()
  bundled = {}
  local n = 0
  for _, dir in ipairs(C.DATA_DIRS) do
    for _, path in ipairs(fileLister(dir)) do
      local ok, text = pcall(fileReader, path)
      if ok and type(text) == 'string' then
        for _, cam in ipairs(C.parseCsv(text)) do
          local key = C.tileKey(tileOf(cam.lat, cam.lon))
          bundled[key] = bundled[key] or {}
          table.insert(bundled[key], cam)
          n = n + 1
        end
      end
    end
  end
  C.stats.bundled = n
  return n
end

------------------------------------------------------------------------------------------------------------------------
-- Each frame: api (BeamNG.Earth's), dt. Keeps the tiles round the player wanted, the cameras near it in game coordinates.

function C.update(dt, api)
  clock = clock + (dt or 0)
  if asking and clock - asking.at > C.TIMEOUT_S then failed(asking.id, table.concat(asking.errs, ' | ') .. ' | timeout') end
  pcall(stepHttp)
  if not (api and api.pose and api.toGame) then return end
  if clock - nearAt < C.NEAR_S then return end
  if api.rebasing and api.rebasing() then return end
  local okP, p = pcall(api.pose)
  if not okP or type(p) ~= 'table' or not p.lat then return end
  nearAt = clock
  if bundled == nil then pcall(C.loadBundled) end
  -- the tiles wanted: from the shipped data, the cache, else (ONLINE) asked for, one at a time
  for _, t in ipairs(C.tilesNear(p.lat, p.lon, C.NEED_M)) do
    local key = C.tileKey(t[1], t[2])
    local tile = tiles[key]
    if not tile and (bundled and bundled[key] or not C.ONLINE) then
      tiles[key] = { state = 'loaded', at = clock, list = bundled and bundled[key] or {} }
      tile = tiles[key]
    end
    if not tile then
      local list = readCache(key)
      if list then tiles[key] = { state = 'loaded', at = clock, list = list } tile = tiles[key] end
    end
    if not asking and (not tile or (tile.state == 'failed' and clock - tile.at >= C.RETRY_S)) then ask(t[1], t[2]) end
  end
  -- the cameras near the player, in game coordinates now
  local out, n = {}, 0
  local cosLat = math.cos(math.rad(p.lat))
  for _, tile in pairs(tiles) do
    for _, cam in ipairs(tile.list or {}) do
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
      local text = c.ms and string.format('Камера через %d м · %d км/ч', math.floor(d / 10 + 0.5) * 10, math.floor(c.ms * 3.6 + 0.5))
        or string.format('Камера через %d м', math.floor(d / 10 + 0.5) * 10)
      if notify then pcall(notify, text) end
    end
  end
end

function C.tiles() return tiles end
function C._reset() tiles, near, nearAt, asking, warned, clock, bundled = {}, {}, -1e9, nil, {}, 0, nil end

return C
