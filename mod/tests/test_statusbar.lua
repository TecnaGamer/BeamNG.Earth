-- luajit mod/tests/test_statusbar.lua  (statusbar.lua: the slim bar at the top: street, place, loading, fps)
local T = dofile((arg[0]:match('^(.*)[/\\]') or '.') .. '/testlib.lua')
local sb = require('beamngEarth/statusbar')

T.check(sb.compose({ street = 'Thames Street', place = 'Baltimore', region = 'Maryland', country = 'United States' },
  'Loading 120/433', 71.4) == 'Thames Street  |  Baltimore, Maryland, United States  |  Loading 120/433  |  71 fps',
  'every part, in order')
T.check(sb.compose({ street = '', place = 'Bishop', region = 'California', country = 'United States' }, nil, nil)
  == 'Bishop, California, United States', 'no street, loaded, no fps yet')
T.check(sb.compose({ street = '', place = '', region = '', country = '' }, nil, 60) == '60 fps', 'nothing known yet')
T.check(sb.compose({ place = 'Monaco', region = 'Monaco', country = 'Monaco' }) == 'Monaco', 'repeats once')
T.check(sb.loadingLine('Far field loading: 150/433 tiles') == 'Loading 150/433', 'far field loading')
T.check(sb.loadingLine('Preparing terrain at 39.1, -76.2 ...') == 'Building terrain', 'a teleport')
T.check(sb.loadingLine('Far field ready (433 tiles)') == nil, 'ready: no loading part')
-- the loading line is its own row (the user, 2026-10-23): the location row never carries it
T.check(sb.loading('Anchor #3', 'Loading 40%  |  trees 2/9') == 'Loading 40%  |  trees 2/9', 'the loading row: the line given')
T.check(sb.loading('Anchor #3', false) == '', 'no load: no loading row')
T.check(not sb.text('Far field loading: 150/433 tiles', 'Loading 40%'):find('Loading', 1, true), 'the location row without it')

-- requests: at once, then not before WHERE_MIN_S and WHERE_STREET_M; the place when online and far / late enough
local p = { x = 0, y = 0, lat = 39.28, lon = -76.59 }
local q = sb.request(0, p, true)
T.check(q and q.type == 'where' and q.online == true, 'the first request asks the place too')
T.check(sb.request(1, { x = 100, y = 0, lat = 39.28, lon = -76.5888 }, true) == nil, 'not within WHERE_MIN_S')
T.check(sb.request(5, { x = 10, y = 0, lat = 39.28, lon = -76.58988 }, true) == nil, 'not without moving')
q = sb.request(5, { x = 100, y = 0, lat = 39.28, lon = -76.5888 }, true)
T.check(q and q.online == false, 'moved 100 m: the street only')
q = sb.request(10, { x = 2000, y = 0, lat = 39.28, lon = -76.5668 }, true)
T.check(q and q.online == true, 'moved 2 km: the place again')
q = sb.request(20, { x = 4000, y = 0, lat = 39.28, lon = -76.5437 }, false)
T.check(q and q.online == false, 'place names off: never online')
sb.onResult({ street = 'Boston Street' })
sb.onResult({ street = 'Boston Street', place = 'Baltimore', region = 'Maryland', country = 'United States' })
local l = sb.location()
T.check(l.street == 'Boston Street' and l.place == 'Baltimore' and l.country == 'United States', 'results kept')
sb.reset()
T.check(sb.location().street == '' and sb.request(30, p, true).online == true, 'a teleport: asked afresh')
-- a teleport lands at x, y ~ 0 again: still a new place (lat / lon), the old one cleared at once
sb.onResult({ street = 'John Muir Trail' })
q = sb.request(40, { x = 0, y = 0, lat = 43.911, lon = 5.2005 }, true)
T.check(q and q.online == true and sb.location().street == '', 'a teleport to another place: asked, old street gone')

-- a long row wraps between its parts (the user, 2026-11-12: "the loading bar gets cut off when to much text is shown")
do
  local long = 'Loading 14%  |  downloading 5 files · worldwide satellite photos · 2.5 MB/s  ·  ground  ·  roads & buildings 3/40'
    .. '  ·  trees 0/12  ·  distant land 10/405'
  local P = sb.parts(long)
  T.check(#P == 8 and P[1].text == 'Loading 14%' and P[1].sep == nil and P[2].text == 'downloading 5 files'
    and P[2].sep == '|' and P[3].sep == '\194\183' and P[8].text == 'distant land 10/405', 'split at | and · (' .. #P .. ')')
  local function measure(s) return #s * 7 end                  -- (7 px a byte)
  T.check(#sb.wrap('Loading 40%', 300, measure) == 1, 'a short row: one line')
  local lines = sb.wrap(long, 300, measure)
  local fits, whole = true, {}
  for i, s in ipairs(lines) do
    if measure(s) > 300 then fits = false end
    whole[i] = s
  end
  T.check(#lines >= 3 and fits, 'every line within the width (' .. #lines .. ' lines)')
  T.check(lines[1]:sub(1, 11) == 'Loading 14%' and (lines[1]:sub(-1) == '|' or lines[1]:sub(-2) == '\194\183'), 'the separator closes its line')
  local joined = table.concat(whole, ' '):gsub('%s+', ' ')
  T.check(joined == long:gsub('%s+', ' '), 'nothing lost, nothing broken inside a part')
  T.check(#sb.wrap('averyveryverylongpartwithoutseparators', 50, measure) == 1, 'a part wider than the screen: its own line')
end
-- tq263: M.text keeps compose's text while nothing it reads changed, and follows every change
do
  sb.reset()
  sb.onResult({ street = 'Main St', place = 'Town', region = 'State', country = 'Land' })
  local a = sb.text()
  T.check(a == sb.compose(sb.location(), nil, nil) and sb.text() == a, 'text memo: same text as compose, kept')
  sb.onResult({ street = 'Second St' })
  T.check(sb.text() == 'Second St  |  Town, State, Land', 'text memo: a new street shows at once')
  sb.onResult({ place = 'City', region = 'State', country = 'Land' })
  T.check(sb.text() == 'Second St  |  City, State, Land', 'text memo: a new place shows at once')
  local sep = sb.SEP; sb.SEP = ' / '
  T.check(sb.text() == 'Second St / City, State, Land', 'text memo: a new separator shows at once')
  sb.SEP = sep
  sb.reset()
  T.check(sb.text() == '', 'text memo: reset empties it')
  sb.onResult({ street = 'Third St' })
  local show = sb.SHOW_FPS; sb.SHOW_FPS = true; sb.frame(20)
  T.check(sb.text() == 'Third St  |  50 fps', 'text memo: the fps (not memoised) shows')
  sb.SHOW_FPS = show
  T.check(sb.text() == 'Third St', 'text memo: and goes again')
  sb.reset()
end
-- (round 17 sweep: the memo is written only after compose returned: a compose that throws leaves the memo as it was,
-- so the next call composes the new location, never a stale or half-written memo)
do
  sb.reset()
  sb.onResult({ street = 'Main St', place = 'Town', region = 'State', country = 'Land' })
  local a = sb.text()
  sb.onResult({ street = 'Other St', place = 'City' })
  -- (compose itself, SEP and the location unchanged: only a transient failure inside compose, so a memo written
  -- before compose returned would match these inputs and hand out the old text)
  local realConcat = table.concat
  table.concat = function() table.concat = realConcat; error('injected failure inside compose') end
  local ok = pcall(sb.text)
  table.concat = realConcat
  T.check(not ok, 'compose threw (test setup)')
  T.check(sb.text() == sb.compose(sb.location(), nil, nil) and sb.text() ~= a, 'after a failed compose: the new text')
  sb.reset()
end
-- the City HUD app shows the place with the bar off too: it is still asked for
do
  sb.reset()
  sb.enabled = false
  T.check(sb.request(1, { lat = 1, lon = 1 }, true) == nil, 'the bar off, no app: not asked')
  local q = sb.request(1, { lat = 1, lon = 1 }, true, true)
  T.check(q ~= nil and q.online == true, 'the bar off, the app there: asked')
  sb.enabled = true
  sb.reset()
end
T.done('test_statusbar')
