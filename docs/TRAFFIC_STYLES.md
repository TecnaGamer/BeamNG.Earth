# Traffic driver styles

Every traffic driver gets a style instead of all of them driving at exactly the limit, and the traffic keeps to its
lanes, overtakes, signals and starts sensibly after a respawn. It began as the add-on Traffic Driver Styles
(yungdmize) and is being built in. **Off by default**: the settings page, *Traffic driver styles* next to *Adaptive traffic amount* (`trafficStyles`).
While it is on, BeamNG.Earth's own speeding (`speeding.lua`) and multi-lane overtaking (`overtake.lua`) are switched
off, because both would fight it over the same cars.

## What it does

| Style | Share (default) | Drives |
|---|---|---|
| calm | 30 % | at the limit or up to 6 % under it, gentle |
| normal | 55 % | +4…+19 km/h on fast roads, +3…+12 km/h in town |
| reckless | 15 % | no cap: as fast as the car, the bends and the traffic ahead allow (aggression 0.55–0.72) |

- **The style by the car.** Power per tonne and 0–100 time of the car the traffic already has decide how likely each
  style is (a 420 hp Bolide is reckless ~6 times in 10, a heavy van rarely).
- **Lanes.** Calm and normal drivers keep to the outer lane of a road with two or more lanes their way, reckless ones
  to the inner one; a respawned car is put in the lane its style likes. Left-hand traffic is mirrored.
- **Overtaking.** On multi-lane roads on either side; on a road with one lane each way a reckless driver passes a slow
  car on the oncoming lane when it is clear for the whole move (its time from the car's power, the oncoming car's
  speed, a straight road with no junction). Aborts back off, wait for the passed car and return smoothly.
- **Turn signals** before every lane change, earlier for calm drivers.
- **The player.** Honk or flash and the car ahead in your lane moves right when it can (10 s memory). A reckless
  driver pushed from behind speeds up if the lane ahead is clear.
- **Respawns.** Cars are not taken away in sight. A respawned car starts at its style's speed, never faster than the
  car ahead in its lane allows (`S.pushCap`, also applied to BeamNG.Earth's own launch), and is not placed on top of
  another car in its lane. Near a junction or before a bend, where `navgraph.launch` doesn't launch at all, it is
  launched softly (`S.softLaunch`: 30 km/h near a junction, 54 down to 30 km/h before a 20-90 degree bend) instead of
  crawling off from a standstill.
- **Speed cameras** (OpenStreetMap `highway=speed_camera`): drivers slow down for them; optionally a warning.
- **Mod cars in traffic** (off by default): installed mod vehicles join the simple traffic, with a soft, capped launch.
- The game's AI still does the driving: the module only sets each car's speed mode, cap, aggression and lane moves.

## How it is wired

- `lua/ge/extensions/beamngEarth/trafficstyles.lua`: the extension `beamngEarth_trafficstyles` (`manual` unload mode,
  `scripts/beamng_earth/modScript.lua`). `setEnabled(on)` is called by `settings.lua` `M.APPLY.trafficStyles`; on
  load it reads `trafficStyles` itself. The window's own *On* writes the setting back.
- `beamngEarth/trafficstyles/`: the pure parts (`styles`, `lanes`, `modcars`, `obstacles`, `cameras`, `sighook`,
  `logger`, `http`) and `data/cameras_ru.csv`.
- The window: **O** (`beamngEarth_trafficStylesWindow`, Options → Controls → Gameplay), imgui, as the add-on had it.
- Its other settings stay in `settings/trafficDriverStyles.json` for now, so players of the add-on keep theirs.
- The traffic logger (`trafficDriverStyles/log_*.jsonl`) is off by default here; the window turns it on.

## Port status

Done (first stage, branch `feature/traffic-styles`):

1. The add-on's code as one built-in extension, its modules under `beamngEarth/trafficstyles/`.
2. The `trafficStyles` setting (Lua schema, the page's store, `ORDER`), `M.APPLY`, the modScript, the key.
3. The add-on's 575 checks as `mod/tests/test_trafficstyles*.lua`, passing under LuaJIT 2.1 (`tools/run_lua_tests.py`),
   with `test_scoping`, `test_settings` and `test_keybinds`.

Still to do, each its own step:

1. **Direct changes instead of runtime patches.** The add-on patches BeamNG.Earth from outside: it switches
   `speeding.ON` and `overtake` off, tunes navgraph constants (`earthTune`), wraps `gameplay_traffic.forceTeleport`,
   the active pool, `trafficUtils.finalizeSpawnPoint`, and asks for prompt tree-collision rebuilds. Built in, these
   become plain code in `navgraph.lua`, `speeding.lua`, `overtake.lua` and `trees.lua`.
2. **The push cap in `navgraph.launch`**, instead of capping the launch inside the vehicle afterwards.
3. **The settings page** instead of the imgui window (shares, lanes, cameras, mod cars), and the settings in
   `beamngEarth.json` with the rest.
4. **BeamMP.** Traffic is shared there; the styles are decided by the car's owner. Not checked with two players yet.
5. Testing in the game on the built-in version (so far only the add-on was driven, many hours, logged).

## Testing

```text
python tools/run_lua_tests.py test_trafficstyles test_trafficstyles_styles test_trafficstyles_lanes \
  test_trafficstyles_modcars test_trafficstyles_obstacles test_trafficstyles_cameras test_trafficstyles_logger \
  test_trafficstyles_sighook test_scoping test_settings test_keybinds
```

On 2026-12-03 these passed (LuaJIT 2.1). The whole Lua suite: 166 passed, 10 failed; the same 10 fail on the
unchanged dev branch in the same checkout (their game and server files are not in it).
