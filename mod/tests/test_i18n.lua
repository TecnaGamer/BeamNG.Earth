package.path = '../beamng_earth/lua/ge/extensions/?.lua;' .. package.path
local game, saved, writes = 'pl_PL', nil, 0
local clock, reads = 100, {}
os.time = function() return clock end
Lua = { getSelectedLanguage = function() return game end }
local messages = {
  ['catalogs.json'] = {en = {name = 'English'}, pl = {name = 'Polski'}, ['pl-PL'] = {name = 'Polski (PL)', aliases = {'pl'}}},
  ['en.json'] = {greeting = 'Hello {name}', base = 'English', files = {one = '{count} file', other = '{count} files'}},
  ['pl.json'] = {base = 'Po polsku'},
  ['pl-PL.json'] = {greeting = 'Cześć {name}', base = 'Niepoprawne {value}',
    files = {one = '{count} plik', few = '{count} pliki', many = '{count} plików', other = '{count} pliku'}},
}
function jsonReadFile(path)
  if path == '/settings/beamngEarth-language.json' then return saved end
  local name = path:match('[^/]+$')
  reads[name] = (reads[name] or 0) + 1
  return messages[name]
end
function jsonWriteFile(path, value, _, _, atomic)
  assert(path == '/settings/beamngEarth-language.json' and atomic)
  writes, saved = writes + 1, value
  return true
end
local i18n = require('beamngEarth/i18n')
assert(i18n.preference() == 'auto')
assert(i18n.language() == 'pl-PL')
assert(i18n.t('greeting', { name = 'Łódź' }) == 'Cześć Łódź')
assert(i18n.t('base') == 'Po polsku')
for count, expected in pairs({[1] = 'plik', [2] = 'pliki', [5] = 'plików', [21] = 'plików', [22] = 'pliki'}) do
  assert(i18n.t('files', { count = count }) == count .. ' ' .. expected)
end
assert(i18n.t('greeting') == 'Cześć —')
assert(i18n.setPreference('en') and writes == 1)
assert(not i18n.setPreference('../no'))
assert(i18n.t('base') == 'English')
local reloaded = dofile('../beamng_earth/lua/ge/extensions/beamngEarth/i18n.lua')
assert(reloaded.preference() == 'en')
assert(reloaded.setPreference('auto'))
game = 'fr_CA'
reloaded.gameLanguageChanged()
assert(reloaded.language() == 'en')
game = 'pl_PL'
local polish, english = messages['pl-PL.json'], messages['en.json']
messages['pl-PL.json'] = false
local damaged = dofile('../beamng_earth/lua/ge/extensions/beamngEarth/i18n.lua')
assert(damaged.t('greeting', { name = 'Łódź' }) == 'Hello Łódź')
assert(damaged.t('missing') == '—')
assert(#damaged.report().issues == 2)
local failedReads = reads['pl-PL.json']
messages['pl-PL.json'] = polish
damaged.gameLanguageChanged()
assert(reads['pl-PL.json'] == failedReads)
clock = clock + 3
damaged.gameLanguageChanged()
assert(reads['pl-PL.json'] == failedReads + 1)
assert(damaged.t('greeting', { name = 'Łódź' }) == 'Cześć Łódź')
messages['en.json'] = false
local missingBase = dofile('../beamng_earth/lua/ge/extensions/beamngEarth/i18n.lua')
assert(missingBase.t('greeting', { name = 'Łódź' }, 'Safe fallback') == 'Safe fallback')
messages['en.json'] = english
clock = clock + 3
missingBase.gameLanguageChanged()
assert(missingBase.t('greeting', { name = 'Łódź' }) == 'Cześć Łódź')

local regional = {
  {'de-DE', 'de_DE', {}, {[0] = 'other', [1] = 'one', [2] = 'other'}},
  {'es-ES', 'es_ES', {'es'}, {[0] = 'other', [1] = 'one', [1000000] = 'many'}},
  {'es-419', 'es_MX', {'es-MX'}, {[0] = 'other', [1] = 'one', [1000000] = 'many'}},
  {'fr-FR', 'fr_FR', {'fr'}, {[0] = 'one', [1.5] = 'one', [2] = 'other', [1000000] = 'many'}},
  {'pt-BR', 'pt_BR', {'pt'}, {[0] = 'one', [1.5] = 'one', [2] = 'other', [1000000] = 'many'}},
  {'pt-PT', 'pt_PT', {}, {[0] = 'other', [1] = 'one', [1.5] = 'other', [1000000] = 'many'}},
  {'ru-RU', 'ru_RU', {'ru'}, {[0] = 'many', [1] = 'one', [2] = 'few', [5] = 'many', [11] = 'many',
    [12] = 'many', [21] = 'one', [-22] = 'few', [1.5] = 'other'}},
  {'ja-JP', 'ja_JP', {'ja'}, {[0] = 'other', [1] = 'other', [2] = 'other'}},
  {'ko-KR', 'ko_KR', {'ko'}, {[0] = 'other', [1] = 'other', [2] = 'other'}},
  {'zh-Hans', 'zh_Hans', {'zh', 'zh-CN'}, {[0] = 'other', [1] = 'other', [2] = 'other'}},
  {'zh-Hant', 'zh_TW', {'zh-TW'}, {[0] = 'other', [1] = 'other', [2] = 'other'}},
}
for _, case in ipairs(regional) do
  local tag, _, aliases, counts = unpack(case)
  local forms = {}
  for _, form in pairs(counts) do forms[form] = '{count}/' .. form end
  forms.other = '{count}/other'
  messages['catalogs.json'][tag] = {name = tag, aliases = aliases}
  messages[tag .. '.json'] = {files = forms}
end
messages['es-ES.json'].base = 'Sibling'
messages['pt-BR.json'].base = 'Sibling'
messages['zh-Hans.json'].base = 'Sibling'

local multilingual = dofile('../beamng_earth/lua/ge/extensions/beamngEarth/i18n.lua')
assert(multilingual.setPreference('auto'))
for _, case in ipairs(regional) do
  local tag, gameTag, _, counts = unpack(case)
  game = gameTag
  multilingual.gameLanguageChanged()
  assert(multilingual.language() == tag, gameTag)
  for count, form in pairs(counts) do
    assert(multilingual.t('files', {count = count}) == count .. '/' .. form, tag .. '/' .. count)
  end
  if tag == 'es-419' or tag == 'pt-PT' or tag == 'zh-Hant' then
    assert(multilingual.t('base') == 'English', tag)
  end
end
assert(multilingual.setPreference('pt-PT'))
game = 'zh_Hans'
multilingual.gameLanguageChanged()
assert(multilingual.language() == 'pt-PT')
-- the game's own ids that are not language tags (the community translation mod's folders) pick a catalog exactly,
-- through catalogs.json gameLocales; Ukrainian and Czech plural rules; tr's English stand-in
messages['catalogs.json'] = {en = {name = 'English'},
  ['ru-RU'] = {name = 'Русский', aliases = {'ru'}, gameLocales = {'ru_RU', 'ru_community', 'ruru_com'}},
  ['uk-UA'] = {name = 'Українська', aliases = {'uk'}, gameLocales = {'uk'}},
  ['cs-CZ'] = {name = 'Čeština', aliases = {'cs'}, gameLocales = {'cs'}}}
messages['ru-RU.json'] = {base = 'По-русски'}
messages['uk-UA.json'] = {base = 'Українською', files = {one = '{count} файл', few = '{count} файли', many = '{count} файлів', other = '{count} файлу'}}
messages['cs-CZ.json'] = {base = 'Česky', files = {one = '{count} soubor', few = '{count} soubory', many = '{count} souboru', other = '{count} souborů'}}
game = 'ru_community'
local community = dofile('../beamng_earth/lua/ge/extensions/beamngEarth/i18n.lua')
assert(community.setPreference('auto'))
assert(community.language() == 'ru-RU', community.language())
assert(community.t('base') == 'По-русски')
for _, id in ipairs({'ruru_com', 'RU_RU'}) do
  game = id
  community.gameLanguageChanged()
  assert(community.language() == 'ru-RU', id)
end
game = 'uk'
community.gameLanguageChanged()
assert(community.language() == 'uk-UA')
for count, expected in pairs({[1] = 'файл', [3] = 'файли', [5] = 'файлів', [11] = 'файлів', [21] = 'файл', [22] = 'файли'}) do
  assert(community.t('files', { count = count }) == count .. ' ' .. expected, 'uk ' .. count)
end
game = 'cs'
community.gameLanguageChanged()
assert(community.language() == 'cs-CZ')
for count, expected in pairs({[1] = 'soubor', [3] = 'soubory', [5] = 'souborů', [21] = 'souborů', [1.5] = 'souboru'}) do
  assert(community.t('files', { count = count }) == count .. ' ' .. expected, 'cs ' .. count)
end
assert(community.tr('greeting', 'Hello {name}', { name = 'Brno' }) == 'Hello Brno')
messages['en.json'] = false
local noCatalogs = dofile('../beamng_earth/lua/ge/extensions/beamngEarth/i18n.lua')
assert(noCatalogs.tr('absent.key', 'Weather: {label}', { label = 'Rain' }) == 'Weather: Rain')
assert(noCatalogs.tr('absent.key', 'No {value}') == 'No —')
messages['en.json'] = english
print('test_i18n: preference, regional fallback, plural rules and catalog recovery passed')
