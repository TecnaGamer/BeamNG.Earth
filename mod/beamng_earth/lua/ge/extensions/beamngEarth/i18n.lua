-- Shared catalogs with the Vue UI. The preference is client-local in the user folder.
local M = { revision = 0 }
local root = '/ui/ui-vue/mods/beamngEarth/locales/'
local settingsPath = '/settings/beamngEarth-language.json'
local catalogs, chain, manifest, choice, game = {}, {'en'}, nil, 'auto', ''
local retryAt, validated = {}, {}
local diagnostics, issues = false, {}
local initialized, nextManifestRead, nextCatalogRead = false, 0, nil
local RETRY_S = 3
local usable    -- (below: a catalog has at least one message English accepts; English is checked against itself)

local function issue(message)
  if issues[message] then return end
  issues[message] = true
  if diagnostics and log then log('W', 'beamngEarth.i18n', message) end
end

local function read(path)
  if not jsonReadFile then return nil end
  local ok, result = pcall(jsonReadFile, path)
  return ok and type(result) == 'table' and result or nil
end

-- The catalog text rules, shared with the Vue side (i18nCore.js visible / untranslated / readable): both read the tables
-- tools/gen_i18n_readable.mjs generates from Unicode data into i18nReadable.lua / i18nReadable.js, and
-- server/tests/test_i18n_readable.py checks they agree on every code point. Two separate questions:
-- visible: something shows (blank = spaces incl. NBSP and U+3000, controls, invisible code points, the Hangul fillers,
--   U+2800). Every message and language name needs it; an ordinary message may be only symbols ('%', '°', '→').
-- untranslated: the text's letters, digits and dots are the key's. A whitelist: nothing else (an invisible or symbol code
--   point) can disguise the key.
-- readable = a letter or digit that shows and not the untranslated key: what a critical text needs.
local tables = require('beamngEarth/i18nReadable')
local READABLE, BLANK = tables.readable, tables.blank

-- (flat inclusive [first, last] pairs, sorted)
local function within(ranges, cp)
  local lo, hi = 1, #ranges / 2
  while lo <= hi do
    local mid = math.floor((lo + hi) / 2)
    if cp < ranges[2 * mid - 1] then hi = mid - 1
    elseif cp > ranges[2 * mid] then lo = mid + 1
    else return true end
  end
  return false
end

-- UTF-8 code point at byte i: cp (nil for a malformed byte, which counts as nothing) and its size in bytes
local function decode(text, i)
  local b = text:byte(i)
  local size, cp = 1, nil
  if b < 0x80 then return b, 1
  elseif b >= 0xF0 and b <= 0xF4 then size, cp = 4, b - 0xF0
  elseif b >= 0xE0 and b < 0xF0 then size, cp = 3, b - 0xE0
  elseif b >= 0xC2 and b < 0xE0 then size, cp = 2, b - 0xC0 end
  if cp then
    for j = i + 1, i + size - 1 do
      local c = text:byte(j)
      if not c or c < 0x80 or c > 0xBF then return nil, j - i end
      cp = cp * 64 + (c - 0x80)
    end
  end
  return cp, size
end

-- (ASCII fast path: a printable ASCII character other than the space shows)
local function visible(text)
  if type(text) ~= 'string' then return false end
  if text:find('[!-~]') then return true end
  local i, n = 1, #text
  while i <= n do
    local cp, size = decode(text, i)
    if cp and not within(BLANK, cp) then return true end
    i = i + size
  end
  return false
end
M.visible = visible

-- The letters, digits and dots of a text (ASCII fast path: READABLE's ASCII part is 0-9 A-Z a-z)
local function keyPart(text)
  if not text:find('[\128-\255]') then return (text:gsub('[^0-9A-Za-z.]', '')) end
  local parts, i, n = {}, 1, #text
  while i <= n do
    local cp, size = decode(text, i)
    if cp and (cp == 0x2E or within(READABLE, cp)) then parts[#parts + 1] = text:sub(i, i + size - 1) end
    i = i + size
  end
  return table.concat(parts)
end

function M.untranslated(text, key)
  return type(text) == 'string' and type(key) == 'string' and keyPart(text) == keyPart(key)
end

function M.readable(text, key)
  if type(text) ~= 'string' or (key ~= nil and M.untranslated(text, key)) then return false end
  if text:find('[0-9A-Za-z]') then return true end
  local i, n = 1, #text
  while i <= n do
    local cp, size = decode(text, i)
    if cp and cp >= 0x80 and within(READABLE, cp) then return true end
    i = i + size
  end
  return false
end

local function normalize(tag)
  if type(tag) ~= 'string' then return '' end
  local value = tag:match('^%s*(.-)%s*$'):lower():gsub('_', '-')
  local language, rest = value:match('^([a-z][a-z][a-z]?)(.*)$')
  if not language then return '' end
  while rest ~= '' do
    local part, remaining = rest:match('^%-([a-z0-9]+)(.*)$')
    if not part or #part < 2 or #part > 8 then return '' end
    rest = remaining
  end
  return value
end
M.normalize = normalize

local function registry()
  local data = read(root .. 'catalogs.json')
  if not data or not data.en then return nil end
  local seen = {}
  for tag, meta in pairs(data) do
    local key = normalize(tag)
    if key == '' or key ~= tag:lower() or seen[key]
      or type(meta) ~= 'table' or not visible(meta.name) then return nil end
    seen[key] = true
  end
  return data
end

-- The catalog for the game's own language id, matched exactly (case aside) against each catalog's gameLocales (the
-- game's folder names, which need not be language tags: the community translation mod's ru_community, ruru_com, pl_com).
local function gameCatalog(id)
  if type(id) ~= 'string' or id == '' or not manifest then return nil end
  local wanted = id:lower()
  for tag, meta in pairs(manifest) do
    if type(meta) == 'table' and type(meta.gameLocales) == 'table' then
      for _, g in ipairs(meta.gameLocales) do
        if type(g) == 'string' and g:lower() == wanted then return tag end
      end
    end
  end
  return nil
end

local function refresh(now, changed)
  local registry = manifest or {}
  local tags, seen = {}, {}
  local previous = chain
  nextCatalogRead = nil
  for tag in pairs(registry) do tags[normalize(tag)] = tag end
  for tag, meta in pairs(registry) do
    if type(meta) == 'table' and type(meta.aliases) == 'table' then
      for _, alias in ipairs(meta.aliases) do
        local key = normalize(alias)
        if key ~= '' then tags[key] = tags[key] or tag end
      end
    end
  end
  -- A catalog with no usable message is a failed read (read again after RETRY_S), not a loaded one: a regional
  -- catalog needs a message English accepts, English one well-formed message of its own. English is read first, so a
  -- regional catalog is only ever checked against an English catalog that passed.
  local function load(tag)
    if catalogs[tag] or now < (retryAt[tag] or 0) then return end
    local catalog = read(root .. tag .. '.json')
    if type(catalog) == 'table' and next(catalog) and usable(catalog, tag == 'en' and catalog or catalogs.en) then
      catalogs[tag], retryAt[tag], changed = catalog, nil, true
      if tag == 'en' then validated = {} end
    else
      retryAt[tag] = now + RETRY_S
      issue((type(catalog) == 'table' and next(catalog) and 'Catalog has no usable message: '
        or 'Could not read catalog: ') .. tag)
    end
  end
  local function add(tag)
    if not tag or seen[tag] then return end
    seen[tag] = true
    chain[#chain + 1] = tag
    if tag ~= 'en' then load('en') end
    load(tag)
    local retry = retryAt[tag]
    if retry and (not nextCatalogRead or retry < nextCatalogRead) then nextCatalogRead = retry end
  end
  local tag = normalize(choice == 'auto' and (gameCatalog(game) or game) or choice)
  chain = {}
  while tag ~= '' do
    local match = tags[tag]
    if match and (#chain == 0 or normalize(match) == tag) then add(match) end
    tag = tag:match('^(.*)%-[^%-]+$') or ''
  end
  add('en')
  if #chain ~= #previous then changed = true end
  for i, current in ipairs(chain) do
    if current ~= previous[i] then changed = true; break end
  end
  if changed then M.revision = M.revision + 1 end
end

local function gameLanguage()
  if Lua and Lua.getSelectedLanguage then
    local ok, language = pcall(Lua.getSelectedLanguage, Lua)
    if ok and type(language) == 'string' and language ~= '' then return language end
  end
  local values = settings and settings.getValue and settings.getValue('uiLanguage')
  if type(values) == 'string' and values ~= '' then return values end
  return ''
end

local function retry(now)
  if not manifest and now >= nextManifestRead then
    manifest = registry()
    if manifest then
      if not manifest[choice] then choice = 'auto' end
      refresh(now, true)
      return
    end
    nextManifestRead = now + RETRY_S
    issue('Could not read locale manifest')
  end
  if nextCatalogRead and now >= nextCatalogRead then refresh(now) end
end

local function init()
  if initialized then
    if not manifest or nextCatalogRead then retry(os.time()) end
    return
  end
  initialized = true
  local data = read(settingsPath)
  choice = data and normalize(data.language) ~= '' and data.language or 'auto'
  game = gameLanguage()
  local now = os.time()
  retry(now)
  if not manifest then refresh(now, true) end
end

function M.language()
  init()
  return chain[1]
end

function M.preference()
  init()
  return choice
end

function M.setPreference(tag)
  init()
  if type(tag) ~= 'string' or (tag ~= 'auto' and (not manifest or not manifest[tag])) or not jsonWriteFile then return false end
  if tag == choice then return true end
  local ok, saved = pcall(jsonWriteFile, settingsPath, {language = tag}, true, nil, true)
  if not ok or not saved then return false end
  choice = tag
  refresh(os.time(), true)
  return true
end

function M.gameLanguageChanged()
  if not initialized then return end
  local nextGame = gameLanguage()
  local changed = nextGame ~= game
  game = nextGame
  local now = os.time()
  if changed and choice == 'auto' then refresh(now) end
  retry(now)
end

local function signature(value)
  if not visible(value) then return nil end
  local keys, names = {}, {}
  local rest = value:gsub('{([a-zA-Z][a-zA-Z0-9_]*)}', function(name)
    if not keys[name] then names[#names + 1], keys[name] = name, true end
    return ''
  end)
  if rest:find('[{}]') then return nil end
  table.sort(names)
  return table.concat(names, ',')
end

-- Cardinal rules for the shipped locales. Counts passed by the HUD are numbers,
-- so the million category applies only to exact, nonzero integer multiples.
local function plural(tag, count)
  if type(count) ~= 'number' or count ~= count or math.abs(count) == math.huge then return 'other' end
  tag = normalize(tag)
  local language = tag:match('^[a-z]+')
  if language == 'ja' or language == 'ko' or language == 'zh' then return 'other' end
  local n = math.abs(count)
  local integer = n == math.floor(n)
  if (language == 'ru' or language == 'uk') and integer then
    local digit, lastTwo = n % 10, n % 100
    if digit == 1 and lastTwo ~= 11 then return 'one' end
    return digit >= 2 and digit <= 4 and (lastTwo < 12 or lastTwo > 14) and 'few' or 'many'
  end
  if n == 1 or (n < 2 and (language == 'fr' or tag == 'pt-br' or tag == 'pt')) then return 'one' end
  if language == 'cs' then
    if not integer then return 'many' end
    if n == 1 then return 'one' end
    return n >= 2 and n <= 4 and 'few' or 'other'
  end
  if language == 'pl' and integer then
    local digit, lastTwo = n % 10, n % 100
    return digit >= 2 and digit <= 4 and (lastTwo < 12 or lastTwo > 14) and 'few' or 'many'
  end
  if n > 0 and n % 1000000 == 0 and (language == 'es' or language == 'fr' or language == 'pt') then return 'many' end
  return 'other'
end

local function messageSignature(value)
  if type(value) ~= 'table' then return signature(value) end
  local expected = signature(value.other)
  if not expected or not (',' .. expected .. ','):find(',count,', 1, true) then return nil end
  for form, text in pairs(value) do
    if form ~= 'one' and form ~= 'few' and form ~= 'many' and form ~= 'other' and form ~= 'zero' and form ~= 'two' then return nil end
    if signature(text) ~= expected then return nil end
  end
  return expected
end

-- The catalogs' key form (tools/check_locales.py KEY, i18nCore.js messageKey): "area.name", dotted, ASCII. A host's
-- error reply ({error = 'temporary'}, an array) has no such key, so it is no catalog, English included.
local function messageKey(key)
  return type(key) == 'string' and key:find('^[a-z][a-zA-Z0-9]*%.') ~= nil and not key:find('[^a-zA-Z0-9.]')
    and not key:find('%.%.') and not key:find('%.$')
end

-- (the same test as M.t's, stopping at the first message that passes; usable(en, en) is true when one English
-- message with the catalogs' key form is well formed)
usable = function(catalog, english)
  if type(english) ~= 'table' then return false end
  for key, template in pairs(catalog) do
    local source = messageKey(key) and english[key]
    if source ~= nil and source ~= false and type(template) == type(source) then
      local actual = messageSignature(template)
      if actual ~= nil and actual == messageSignature(source) then return true end
    end
  end
  return false
end

function M.t(key, params, emergency)
  if type(key) ~= 'string' then
    issue('Invalid translation key')
    return emergency or '—'
  end
  init()
  local english = catalogs.en and catalogs.en[key]
  for _, tag in ipairs(chain) do
    local catalog = catalogs[tag]
    local template = catalog and catalog[key]
    if template ~= nil then
      local checkKey = tag .. '/' .. key
      local valid = validated[checkKey]
      if valid == nil then
        local actual = messageSignature(template)
        valid = type(template) == type(english) and actual ~= nil and actual == messageSignature(english)
        validated[checkKey] = valid
        if not valid then issue('Invalid message: ' .. checkKey) end
      end
      if valid then
        if type(template) == 'table' then
          local count = type(params) == 'table' and params.count
          if type(count) ~= 'number' or count ~= count or math.abs(count) == math.huge then issue('Invalid count: ' .. key) end
          local form = plural(tag, count)
          template = template[form] or template.other
        end
        if not template:find('{', 1, true) then return template end
        return (template:gsub('{([a-zA-Z][a-zA-Z0-9_]*)}', function(name)
          local value = type(params) == 'table' and params[name] or nil
          if type(value) == 'string' or (type(value) == 'number' and value == value and math.abs(value) < math.huge) then
            return tostring(value)
          end
          issue('Missing or invalid parameter: ' .. key .. '/' .. name)
          return '—'
        end))
      end
    end
  end
  issue('Missing English message: ' .. key)
  return emergency or '—'
end

-- Text for BeamNG's toasts (title and message) and confirmation dialog bodies, which the game passes through its BBCode
-- parser and then compiles as a Vue template (ToastItem.vue, Confirmation.vue -> DynamicComponent): shown as written,
-- whatever a catalog, a server or another player's name holds. A <br> (the catalogs' paragraph break) becomes a newline,
-- which the BBCode parser turns back into a break. (A dialog's title and button labels are plain Vue text already.)
local LITERAL = { ['&'] = '&amp;', ['<'] = '&lt;', ['>'] = '&gt;', ['['] = '&#91;', [']'] = '&#93;', ['{'] = '&#123;',
  ['}'] = '&#125;' }
function M.literal(text)
  if type(text) ~= 'string' then return text end
  return (text:gsub('<[bB][rR]%s*/?>', '\n'):gsub('[&<>%[%]{}]', LITERAL))
end

-- Native confirmation dialogs carry their own English disclosure and action labels. (Drawn every frame: the last
-- answer per key is kept while its text is unchanged.)
local checked = {}
function M.critical(key, params, fallback)
  local text = M.t(key, params, fallback)
  local last = checked[key]
  if not (last and last.text == text) then
    last = {text = text, ok = M.readable(text, key)}
    checked[key] = last
  end
  if not last.ok then return fallback end
  if params then
    for _, value in pairs(params) do
      if not text:find(tostring(value), 1, true) then return fallback end
    end
  end
  return text
end

-- A critical ImGui widget label: ImGui hides everything after '##' (and '###') as the widget's id, and ours appends its
-- own '###id', so a translation holding the delimiter would hide the disclosure or the action: English instead.
function M.label(key, params, fallback)
  local text = M.critical(key, params, fallback)
  if text ~= fallback and text:find('##', 1, true) then return fallback end
  return text
end

function M.report()
  init()
  diagnostics = true
  local result = {active = chain[1], detected = game, preference = choice, issues = {}}
  for message in pairs(issues) do result.issues[#result.issues + 1] = message end
  table.sort(result.issues)
  return result
end

return M
