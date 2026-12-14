-- Shared catalogs with the Vue UI. The preference is client-local in the user folder.
local M = { revision = 0 }
local root = '/ui/ui-vue/mods/beamngEarth/locales/'
local settingsPath = '/settings/beamngEarth-language.json'
local catalogs, chain, manifest, choice, game = {}, {'en'}, nil, 'auto', ''
local retryAt, validated = {}, {}
local diagnostics, issues = false, {}
local initialized, nextManifestRead, nextCatalogRead = false, 0, nil
local RETRY_S = 3
local usable    -- (below: a regional catalog has at least one message English accepts)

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

local function registry()
  local data = read(root .. 'catalogs.json')
  if not data or not data.en then return nil end
  local seen = {}
  for tag, meta in pairs(data) do
    local key = normalize(tag)
    if key == '' or key ~= tag:lower() or seen[key]
      or type(meta) ~= 'table' or type(meta.name) ~= 'string' or not meta.name:find('%S') then return nil end
    seen[key] = true
  end
  return data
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
  -- A regional catalog with no message English accepts is a failed read (read again after RETRY_S), not a loaded
  -- one; English is read first so the check has its source.
  local function load(tag)
    if catalogs[tag] or now < (retryAt[tag] or 0) then return end
    local catalog = read(root .. tag .. '.json')
    if type(catalog) == 'table' and next(catalog) and (tag == 'en' or usable(catalog, catalogs.en)) then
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
  local tag = normalize(choice == 'auto' and game or choice)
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
  if type(value) ~= 'string' or not value:find('%S') then return nil end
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
  if language == 'ru' and integer then
    local digit, lastTwo = n % 10, n % 100
    if digit == 1 and lastTwo ~= 11 then return 'one' end
    return digit >= 2 and digit <= 4 and (lastTwo < 12 or lastTwo > 14) and 'few' or 'many'
  end
  if n == 1 or (n < 2 and (language == 'fr' or tag == 'pt-br' or tag == 'pt')) then return 'one' end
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

-- (the same test as M.t's, stopping at the first message that passes)
usable = function(catalog, english)
  if type(english) ~= 'table' then return false end
  for key, template in pairs(catalog) do
    local source = english[key]
    if source ~= nil and type(template) == type(source) then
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

-- Native confirmation dialogs carry their own English disclosure and action labels.
function M.critical(key, params, fallback)
  local text = M.t(key, params, fallback)
  local line = text:match('^%s*(.-)%s*$')
  if line == key or line == '—' or line == '–' or not line:find('[%w\128-\255]') then return fallback end
  if params then
    for _, value in pairs(params) do
      if not text:find(tostring(value), 1, true) then return fallback end
    end
  end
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
