# Game and UI adapter review

The [Rust migration](RUST_MIGRATION.md) retains only the integration code BeamNG requires. This is the first group of interfaces reviewed at `a025bbd5`. All paths below are relative to `mod/beamng_earth/`. The review applies to the named interfaces. It does not approve every function in the containing files. Keep the existing paths operational until a Rust replacement passes parity checks.

| Interface and source | Why an adapter is needed | Rust work and release check |
| --- | --- | --- |
| Mod registration in `scripts/beamng_earth/modScript.lua`, `scripts/beamng_earth_sky/modScript.lua` and `scripts/beamng_earth_weather/modScript.lua` | BeamNG's mod manager discovers and runs these Lua entry points on mount. They register extensions with manual unload mode. | Keep extension registration and the engine handover. Review copy selection and version policy separately. Join and leave BeamMP, change levels and verify that only one active copy handles callbacks. |
| Game callbacks in `lua/ge/extensions/beamngEarth/core.lua` | The engine calls extension lifecycle, update and pre-render hooks at different points in the physics and camera cycle. Scene objects must be applied through the game APIs in the right phase. | Keep engine reads, event forwarding and scene changes there. Move planning and data preparation into the server. Test a teleport, terrain swap, rebase and server restart. Verify that no frame waits on a synchronous server round trip. |
| `lua/ge/extensions/beamngEarth/sky.lua` and `weather.lua` in the same directory | Mission and update callbacks apply clock, environment and shader settings. Manual changes and unloading have to return control to the game. | Move time zone, sky target and weather conversion rules into Rust. Check manual overrides, transition to disabled and mission exit. Preserve disabled-state work limits. |
| `shaders/beamngEarth/precipNearV.hlsl` | The game's ShaderData loads this vertex shader by path. It fades precipitation close to the camera. | Retain required GPU rendering code only. Check the near fade in rain and snow on both render paths, then turn the setting off and verify stock rendering. |
| `ui/ui-vue/mods/beamngEarth/index.js` and `mainMenuTile.js` in the same directory | The game's UI loader awaits onLoad and onUnload. The bridge registers pause tabs, menu entries and map routes, and releases them on unmount. | Keep lifecycle, registration and display. Move application decisions to Rust. Test repeated reloads, missing replies, route changes and disappearing files during a BeamMP join. |
| `lua/ge/extensions/beamngEarth/dashboard.lua` and `vehicles/common/beamng_earth_dashboard.{html,css,js}` | BeamNavigator provides the vehicle material tag through requestVehicleDashboardMap. The vehicle WebView displays the canvas with the local HTML, stylesheet and script. | Keep registration and rendering. Separate tile selection and geographic calculations from the display. Test vehicle changes, missing imagery, switching levels and restoration of the stock navigator. |
| `ui/modules/apps/BeamNGEarth{Altitude,Banner,Credits,Status}/app.js` | The HUD consumes Angular directives and scope events. The apps register display callbacks and release timers on destruction. | Keep engine telemetry reads and display bindings. Review calculations, embedded Lua and timer policy before sign-off. Toggle each app repeatedly and check for duplicate timers or updates after destruction. |

## Offline evidence

Run the following from the repository root. At the reviewed commit the five LuaJIT suites reported 1,844 passing checks in total. Both Node test files passed. These tests use stand-ins for game services. The release checks in the table still need a live game.

```sh
(cd mod/tests && for suite in core_stubbed sky weather weather_off dashboard; do
    luajit "test_${suite}.lua" || exit 1
done)
node --test mod/tests/test_ui_lifecycle.mjs mod/tests/test_mainmenu_tile.mjs
```

## Remaining review

Use `python3 tools/portcheck/shipping.py --files` to reconcile the table against the full payload. Review unlisted scripts and Vue components individually, including code generated from assets. For each retained path record the specific engine contract, the data crossing it and the result of its live test. Recheck the unpacked EXE and AppImage before counting any adapter as complete.
