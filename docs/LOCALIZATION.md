# BeamNG.Earth localization

Choose **Interface → Interface language** from the BeamNG.Earth settings page. **Automatic (game language)** follows BeamNG.drive. You can also choose a language manually. The list is built from the installed catalogs.

The in-game preference lives in `settings/beamngEarth-language.json` in the current BeamNG user folder. The mod saves it separately from graphics, world, and server settings. Changing it updates the mod's open Vue views, the pause menu buttons, and Lua messages as they are redrawn. An already displayed game confirmation dialog retains the text with which it opened. The host game's HUD app library and key bindings follow the game's language. Route metadata is presented to BeamNG when the routes register.

The launcher selects a language at process startup. It uses `--language pl-PL`, else `BNE_LANGUAGE=pl-PL`, else the language chosen in the game's options (`userLanguage` in the game's `settings/cloud/settings.json`, matched through `gameLocales`), else the operating system locale. The language is not a world setting: changing it does not change cached or shared world data. The Add-ons page is still in English; its translations are planned for a later update. Server logs, command-line flags, protocol values and third-party content use their original conventions.

## Supported languages

The language picker covers the 13 official BeamNG.drive interface variants, plus Ukrainian and Czech, which the game offers only through the community translations mod. The game locale IDs below match the translation folders shipped with BeamNG.drive 0.40.6. [Steam language list](https://store.steampowered.com/app/284160/BeamNGdrive/)

| Display name | BeamNG.Earth catalog | BeamNG.drive locale |
| --- | --- | --- |
| English | `en` | `en-US` |
| Deutsch (Deutschland) | `de-DE` | `de_DE` |
| Español (España) | `es-ES` | `es_ES` |
| Español (Latinoamérica) | `es-419` | `es_419` |
| Français (France) | `fr-FR` | `fr_FR` |
| 日本語 (日本) | `ja-JP` | `ja_JP` |
| 한국어 (대한민국) | `ko-KR` | `ko_KR` |
| Polski | `pl-PL` | `pl_PL`, `pl_com` |
| Português (Brasil) | `pt-BR` | `pt_BR` |
| Português (Portugal) | `pt-PT` | `pt_PT` |
| Русский (Россия) | `ru-RU` | `ru_RU`, `ru_community`, `ruru_com` |
| 中文（简体） | `zh-Hans` | `zh_Hans` |
| 中文（繁體） | `zh-Hant` | `zh_Hant` |
| Українська (partial) | `uk-UA` | `uk` (community translations mod) |
| Čeština (partial) | `cs-CZ` | `cs` (community translations mod) |

Each of the 13 catalogs covers all 1,260 shared keys. The Ukrainian and Czech catalogs cover 1,027 of them; the other 233 show in English. Such a catalog is marked `"partial": true` in `catalogs.json`, and `python tools/check_locales.py` lists its missing keys. Remove the mark when the catalog is complete. A few newer settings (the three street lamp settings) have no keys yet and show English in every language. The translated catalogs were prepared with AI assistance and need community language review, especially for regional wording, specialist terminology and layout. The validator reports the exact coverage and missing keys for each language.

Language IDs are matched case-insensitively and accept both hyphens and underscores. The manifest also records aliases. For example, `es-MX` selects `es-419`, `pt` selects `pt-BR`, `zh-CN` selects `zh-Hans`, and `zh-TW` or `zh-HK` selects `zh-Hant`. The unqualified `es` defaults to `es-ES`, and `zh` defaults to `zh-Hans`.

## Update a translation

The mod catalogs live in [the locales folder](../mod/beamng_earth/ui/ui-vue/mods/beamngEarth/locales). They are UTF-8 JSON objects. `en.json` is the reference, and `pl-PL.json` contains Polish messages. Dot-separated keys group texts by feature.

1. Find the message in `en.json` by its English wording or key.
2. Edit the same key in your language. Copy placeholder names exactly and use plain text.
3. Run the validator and check the affected view in BeamNG.drive.
4. Open an issue or pull request in this repository. Include the locale, key, the suggested wording and, where helpful, a screenshot showing the context.

Labels in the host game's HUD app library and input binding screen have their own namespaced `beamngEarth.*` files in [the native locale folder](../mod/beamng_earth/locales/translations). The game discovers these files using its own locale IDs such as `en-US` and `pl_PL`.

## Add a language

1. Add a file named for the locale, such as `pt-BR.json`. The name must be a plain language tag: letters and digits in hyphen-separated parts, starting with a two- or three-letter language code. The launcher ignores a `catalogs.json` entry whose name has dots, slashes, spaces or underscores, or is a Windows device name such as `con`, and uses English instead.
2. Register it in `catalogs.json` with its name in that language and its direction (`ltr` or `rtl`). Declare an optional alias for an engine locale that should use that translation. For example, the supported alias `pl` resolves to `pl-PL`. A separate general-purpose `pl` catalog can take over that alias in the future.
3. Add the entries you can translate. A partial file is enough to make the language selectable.
4. For the HUD library and controls, put a complete game-owned catalog in the corresponding game locale folder and record its exact folder name in the manifest's `gameLocale` field. Do this only for a folder the game itself ships: every folder under `locales/translations` is a language in the game's own list, for every player.
5. When the game or a translation mod uses folder names that are not language tags (`ru_community`, `ruru_com`), or a language has no folder in the stock game, list the names in `gameLocales`. An exact match there (upper and lower case are the same) selects the catalog before any tag matching, in the UI, in Lua and in the launcher.

The sequence is the selected catalog, any explicitly registered parent catalog, and English. Generic aliases select a default variant when the requested locale has no match. An explicit regional or script selection keeps its own wording, with English filling its gaps when no parent catalog exists. For example, a missing Traditional Chinese message falls back to English. Invalid text or incompatible placeholders also fall through to the next catalog. Vue uses the selected language for display numbers and dates, with the source message's language for numbers embedded in a fallback message. Place names, coordinates, configuration keys, action IDs and values on the wire are separate from the messages. Game display settings still select the available metric or imperial units. Catalog metadata sets text direction at feature roots. A future RTL translation needs layout and input testing.

The UI shares in-flight catalog reads and caches successful results for the mounted mod. A timed-out or invalid response can be retried on the next locale selection after a short cooldown. If English is temporarily unavailable, localizable labels show a placeholder until English is readable again. Remounting reads the catalog from the current copy of the mod.

## Add a message

Add an English sentence or label with a stable key that describes its purpose. In Vue import `t` from `./i18n.js`. Bind the output as text or an ordinary text attribute. Leave input values and preference IDs as their existing values. In Lua use `require('beamngEarth/i18n').t(key, params)`. The launcher uses `localization.t(key, **params)` for its `launcher.*` messages.

```vue
<span>{{ t('settings.updateYouHave', { latest: update.latest, current: update.current }) }}</span>
```

Write named placeholders as `{latest}` and `{current}`. Every translation of that key must use the same names. Pass strings and finite numbers. Templates are interpolated once and placed as text. An absent or invalid parameter renders as an em dash. A missing English key also renders an em dash and appears in diagnostics. For a notice kept in Vue state, `notice(key, params)` defers translation until the view renders it.

Confirmation copy needs a readable English backup when the catalog is unavailable. Pass text meant for a game toast or a confirmation dialog's body through `i18n.literal` in Lua: the game reads those as BBCode and compiles them as a Vue template, and `literal` makes them show as written. Use `criticalText` in Vue or `i18n.critical` in Lua for sensitive warnings and action labels. Check that the warning and controls are rendered before authorizing an operation that needs confirmation. The launcher checks each `launcher.*` and `enginePatch.*` text before using it. Use spaces, not tabs: a console shows a tab as up to 8 columns, so tabs could scroll the screen within the limits below. A text is not used if it has a NUL, a tab or another control character (other than a line break), a lone surrogate or a bidi control, or if it would scroll the screen: more than 400 characters, more than 6 line breaks, 3 line breaks with only blanks between them, or 40 blanks in a row. The console line the player answers on (`launcher.update.prompt`, `launcher.multiplayer.installChoices`) must be one line of at most 120 characters. A translation that fails a check falls back to the English text of that key. An English text that fails a check is not used at all. If that text is the update question, or the console prompt when no pop-up can be shown, the update is not offered and the game starts without updating. If it is part of the BeamMP notice or choices, BeamMP setup is skipped. The update pop-up shows its text as written (zenity is given `--no-markup`; text with a tag goes to the console instead of kdialog).

Plural messages are JSON objects keyed by cardinal category. Include `other` and the same placeholders in every form, including `{count}`. The Polish download indicator uses the four forms below.

```json
{
  "hud.loading.files": {
    "one": "pobieranie: {count} plik",
    "few": "pobieranie: {count} pliki",
    "many": "pobieranie: {count} plików",
    "other": "pobieranie: {count} pliku"
  }
}
```

Pass `count` as a number. Vue uses `Intl.PluralRules` with the locale that supplied the message. Lua handles the cardinal categories of the shipped locales, including Russian, Ukrainian, Polish and Czech forms, regional Portuguese rules and the single form used in Japanese, Korean and Chinese. If a future language needs other categories for Lua-owned messages, extend that function and the tests. The launcher uses scalar messages.

## Validate and inspect coverage

Run these commands from the repository root.

```shell
python tools/check_locales.py
python tools/check_locales.py --format json --require-all
node --test mod/tests/test_i18n.mjs
python tools/run_lua_tests.py test_i18n
python server/tests/test_check_locales_tool.py
python server/tests/test_localization.py
```

The report compares every registered catalog with English and flags malformed JSON, duplicate keys, invalid value types, placeholder and plural mismatches, unknown keys and missing or unused references. A translation must have exactly English's placeholders: the same named `{name}` placeholders, each as many times, and no extra printf-style conversion such as `%s`. It also checks each declared game catalog against this mod's HUD and input binding metadata.

A missing reference is a key the code names but English lacks. The validator finds keys written out in full as string literals in the mod's Vue, JavaScript and Lua code and in the launcher's `launcher.py` and `apppaths.py`, wherever they appear: in translation calls and wrappers, settings fields such as `name:` and `desc:`, and lookup tables. Comments do not count. A literal counts as a key when it starts with a namespace that English already uses, such as `map.` or `settings.`, or when it is the first argument of a translation call. Write every key out in full somewhere. A key assembled at run time, such as `` `map.cacheMode.${mode}` ``, is not seen. The English keys it builds then fail as unused unless they also appear in full.

Coverage is by catalog entry. It measures the keys in the catalog and depends on the inventory of strings brought into the system. Partial locales pass unless they are marked required with `--require` or `--require-all`. The quality gate runs `--require-all`, so every locale registered in `catalogs.json` must be complete, unless it is marked `"partial": true` there.

For live diagnostics, run `window.beamngEarthLocalization()` in BeamNG.drive's UI JavaScript console. It reports the detected game language, preference, active catalog, coverage, missing keys, fallback lookups observed after diagnostics were enabled, and validation messages. For the Lua side, run `dump(require('beamngEarth/i18n').report())` in the game engine Lua console. Both diagnostics deduplicate warnings. The console tools avoid adding a persistent developer panel to the HUD.

## Check a change in the game

1. Use a disposable BeamNG user folder and install the modified mod. Set the game language to Polish, leave the mod set to Automatic and open its pause-menu settings and full settings page.
2. Switch to English and back to Polish with settings open. Check that the selected page, visible rows, tooltips, side card and pause menu labels update. Reopen the game and confirm that the choice and existing graphics and world settings were retained.
3. Set the game to a language absent from the manifest and select Automatic in the mod. Check English fallback. In a test copy, remove one Polish key and check that its English text renders alongside Polish. Restore the original catalog after testing.
4. Open the welcome screen, 2D and 3D maps, search for a location, create and rename a bookmark, set a GPS route and teleport. Repeat with both game measurement units. Check that text wraps at normal UI scale and at higher DPI.
5. Start the companion server. Check the offline banner, loading HUD (1, 2, 5 and 21 downloads), auto-drive and map cache messages. Join a BeamMP Earth server to check its recommendation dialog, the player list, and the HUD during mod reloads.
6. Check the source launcher with `--language pl-PL`, including a failed connection and the update prompt when available. Test each supported packaged OS before a release.
