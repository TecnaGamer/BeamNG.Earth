# Traffic driver styles

Every traffic driver gets a style instead of all of them driving at exactly the limit, and the traffic keeps to its
lanes, overtakes, signals and starts sensibly after a respawn. It began as the add-on Traffic Driver Styles
(yungdmize) and is being built in. **Off by default**: the settings page, *Experimental*, *Traffic driver styles* (`trafficStyles`).
While it is on, BeamNG.Earth's own speeding (`speeding.lua`) and multi-lane overtaking (`overtake.lua`) are switched
off, because both would fight it over the same cars.

**Off, it is not loaded and changes nothing.** `settings.lua` (`M.APPLY.trafficStyles`) loads the extension and its
modules only when the setting goes on, and unloads them when it goes off (`mod/tests/test_trafficstyles_load.lua`), so
`beamngEarth_trafficstyles`, and with it its `api`, is nil while off. Loaded but off, it still has no `onUpdate` and no traffic event hooks while the setting is off (they
are put in place only when it is switched on, as `airtraffic.lua` does), wraps nothing, tunes nothing, sends nothing
to any car and writes no log; its window key (Ctrl+Alt+D) only shows where to switch it on. Switched off (or
unloaded), everything it changed is put back at once: its cars get their legal speed and their own launch back (no
push cap left), its mod cars are removed, BeamNG.Earth's speeding, overtaking, navgraph values and road reload timing
are restored, and every wrapper is taken off (`restoreAll`; `mod/tests/test_trafficstyles_onoff.lua`).

## What it does

| Style | Share (default) | Drives |
|---|---|---|
| calm | 30 % | at the limit or up to 6 % under it, gentle |
| normal | 55 % | +4…+19 km/h on fast roads, +3…+12 km/h in town |
| reckless | 15 % | no cap: as fast as the car, the bends and the traffic ahead allow (aggression 0.55–0.72) |

- **The style by the car.** Power per tonne and 0–100 time of the car the traffic already has decide how likely each
  style is (a 420 hp Bolide is reckless ~6 times in 10, a heavy van rarely).
- **The country** (`S.COUNTRY`, the window's switch): the shares and how far over the limit by the country the road graph
  names (`graph.rules.country`). The figures are estimates, from `speeding.lua`'s own profiles and what each country fines.
- **Germany's motorways with no limit** (`S.openRoad`, its own switch): calm 105–130, normal 125–170 km/h, reckless as
  ever. The graph does not pass "none" on: a motorway at the class default of 120 is taken for open, so on a straight a
  signed 120 is too. The speed sign on the screen shows sign 282 there.
- **Heavy vehicles** (7 m and longer, or over 3.5 t): never reckless, the outer lane, 82–98 km/h at most.
- **Lanes.** Calm and normal drivers keep to the outer lane of a road with two or more lanes their way, reckless ones
  to the inner one; a respawned car is put in the lane its style likes. Left-hand traffic is mirrored.
- **Overtaking.** On multi-lane roads on either side; on a road with one lane each way a reckless driver may pass a slow
  car on the oncoming lane when the mod judges it clear for the whole move (its time from the car's power, the oncoming
  car's speed, a straight road with no junction). Everything is checked when the pass is set up and checked again on the
  tick the car pulls out, after its signal; if anything changed, it stays in its lane. Aborts back off, wait for the
  passed car and return. This is an estimate from the road graph and the cars the AI sees, not a guarantee: head-on
  near misses are still possible and have not been measured on the built-in version.
  A reckless driver with a lane beside it starts to pass up to 130 m before the slower car (`LN.earlyLead`, the road's
  bend taken out by `LN.unbend`). Nobody moves back in front of a car to be passed again within 12 s, or straight back to
  the lane just left (`LN.catchUp`, `LN.justLeft`).
- **Turn signals** (`turnSignals`, in each car): from the car's own route, for turns, exits and lane changes; what the
  game's AI leaves on is put out. A lane move is signalled first (2.2 s calm, 1.0 s normal, 0.4 s reckless) and made as
  soon as the lane is free, or dropped after 3 s more.
- **The lane for the exit.** The car tells the turn ahead on its route: it gets over in time, one lane at a time
  (`LN.turnStep`), and makes no move away from it (`LN.turnBars`).
- **The player.** Honk or flash and the car ahead in your lane moves right when it can (10 s memory). A reckless
  driver pushed from behind speeds up if the lane ahead is clear.
- **Respawns.** Cars seen by the camera are held back from being taken away (for a while, not for ever). A respawned
  car is pushed towards its style's speed, capped by the car ahead in its lane (`S.pushCap`, also applied to BeamNG.Earth's
  own launch inside the car): that car's measured speed, or, if it was respawned in the same moment, the speed its own
  launch is known to get (until that is known, its measured speed, so usually no push). Near a junction there is no push
  at all, as with `navgraph.launch` (a red light, a stop line or a blocked crossing are not looked at). Before a bend it
  is pushed softly (`S.softLaunch`: 54 down to 30 km/h before a 20-90 degree bend). Fewer rear-end crashes after a
  respawn were seen with the add-on; on the built-in version this is not measured yet.
- **Speed cameras** (OpenStreetMap `highway=speed_camera`): drivers slow down for them; optionally a warning. Offline:
  the mod makes no network request. The data is `data/cameras_ru.csv` (a snapshot of 2026-11-29, ODbL, see
  `data/NOTICE.md`; refreshed by hand with the maintainer tool `tools/update_cameras.py`, never by the game) plus any
  CSV files the player puts in `trafficDriverStyles/cameras/` in the user folder. Reading is bounded and streamed (at
  most 8 user files; a file read in 64 KB pieces, at most 256 KB and 2000 lines a frame, never more than 8 MB + 1 byte
  of it, and one known by its size to be over 8 MB is not opened; 200 000 cameras in all); a file over a limit or with
  no camera in it is left out, and a new reading replaces the data in use only once complete. Only the 0.1 degree tiles within 3 km of the player are kept.
- **Simplified cars' power** (`topspec`, `topSpeed` in the car; its own switch): past 90 km/h a `simple_traffic` car gets
  the power its full car's figures (top speed, horsepower) call for; it was out of breath at about 150 km/h.
- **Mod cars in traffic** (off by default): installed mod vehicles join the simple traffic, with a soft launch: pushed to 50 km/h, then helped on
  to the traffic's speed (`modPush.lua`).
  One too many for the adaptive amount rests, switched off, and is woken when there is room (`_modCarRest`).
- **Semis** (its own switch): while hwTraffic is installed, up to two of its one-vehicle semis (`us_semi`,
  `hwt_articulated*.pc` in its own zip; nothing of it is included here), only while the player is on a road of 60 km/h and
  more or with two lanes one way; none in BeamMP with shared traffic. Distances are measured to their tail (`MC.tail`).
- **At traffic lights** (`sighook`, in each car): the AI stops at the line, not 2 m past it; a reckless driver runs a
  yellow only when it cannot stop in comfort and the line is under 3 s away. US stop entries from navgraph are marked
  `calibrated` (their position already carries the front-bumper compensation); `sighook.moved()` does not apply the
  3 m stop shift to those action-3 entries, while traffic lights and non-US stops keep it. BeamNG.Earth's junctions keep their cycle
  when the road graph is applied again (`onTrafficSignalsReset`: every `bne_*` sequence put back where its own clock
  says, instead of starting over at its first step on each apply). Red runs and late stops go to the log (`stopline`).
- **Stuck cars cleared**: witnesses of a crash do not stop in their lane; insurance stops between two traffic cars, and
  any stop after a bump on a fast road, are let go; wrecks and face-offs blocking a queue are moved or put elsewhere;
  backing up into the car behind and U-turns off fast roads are stopped in the car (`revGuard`, `turnLanes`).
  Such a car is held with the parking brake once it stands: with the AI's arcade gearbox its brake pedal is the reverse
  throttle. A route that folds back on itself (A B C B A) is replaced from the fold on by the road's own way on
  (`turnLanes.unfold`), and after a lane change the plan's nodes keep the new lane (`turnLanes.keepLane`).
- **Obstacles** (`obstacles`): a car stops only for what it would touch (a ray along the road at its own place across it),
  not for a rail or post beside its lane; on other maps than BeamNG.Earth's nothing counts as invisible. Ground missing
  for under 2 s (a road rebuild) is no pit; missing 250 m and more from the player, it is the end of what is loaded.
- **Parked cars in a lane** (`parked`, its own switch): a parking spot that shuts a lane is banned, the car on it moved to
  a free one 120–400 m from the player when unseen, or once a car has waited 6 s behind it. All undone when switched off.
- **Respawn spots**: none right in front of the player or an AI car coming fast; a respawn put too close is put back
  again, farther; a car put onto a bridge's deck, not under it; sub-half-metre seams by junctions taken out of the
  graph (`seams`). None within BeamNG.Earth's edge guard (`navgraph.GUARD_M`), where the car would be taken away again at
  the next look, and none within 110 m of another BeamMP player.
- **Nothing vanishes in sight.** A lowered traffic amount switches off unseen cars only and waits for the rest
  (`_poolLower`); a car up to 600 m off counts as seen when it is about to go, and so does one near another BeamMP player.
- **Launched at the player's pace.** A reckless car put back on a road limited to 79 km/h or more, facing the player's
  way, starts at the player's speed (162 km/h at most); on a fast one-way road also near a slip road's junction.
- **Lane changes** for a turn wait while the target lane is taken (`turnLanes`); a pass is driven at its pass speed once
  on the oncoming lane; a car flashed by the player in the inner lane yields more readily.
- **After a launch** the car goes straight into the gear for its speed (`launchGear`, by the speed over
  the ground, also on ice); traffic engines start warm
  (`warmEngine`: no cold-exhaust vapour in winter).
- **Winter** (`winter`, `winterDrive`): with BeamNG.Earth's own slowing on snow (`speeding.lua`) switched off, the grip
  BeamNG.Earth's `winter.lua` reports caps calm and normal drivers, softens throttle and launches, and stops oncoming
  passes on slippery roads; in the car the AI plans with its share of the real grip. Note for `winter.lua`: in 0.41
  `obj:getStaticFrictionCoef()` already follows the slippery ground (0.47 on asphalt at -11 C, 2026-12-17), so the AI's
  `staticFrictionCoefMult` set to the road's grip counts the grip twice; `winterDrive` works the multiplier out from
  what the game says for the cars it drives. The icy spots come from the add-on Winter Road Grip, if it is installed:
  before one a driver lifts off (at most 5 km/h under its speed at a time); a reckless one keeps its speed.
- **hwTraffic beside it** (`hwcompat`): cars hwTraffic takes are handed over with everything of this module taken out,
  its model cars are seen by ours, and the game's traffic is set up again when hwTraffic emptied it. No robot delivery
  vans on fast roads.
- The game's AI still does the driving: the module only sets each car's speed mode, cap, aggression and lane moves.

## How it is wired

- `lua/ge/extensions/beamngEarth/trafficstyles.lua`: the extension `beamngEarth_trafficstyles` (loaded by
  `settings.lua` while the setting is on, not by `modScript.lua`). `setEnabled(on)` is called by `settings.lua` `M.APPLY.trafficStyles`; on
  load it reads `trafficStyles` itself. The window's own *On* writes the setting back.
- `beamngEarth/trafficstyles/`: the pure parts (`styles`, `lanes`, `modcars`, `obstacles`, `cameras`, `sighook`,
  `logger`, `stopline`, `seams`, `hwcompat`, `winter`, `topspec`,
  `parked`) and `data/cameras_ru.csv` with its `data/NOTICE.md`.
- `lua/vehicle/extensions/beamngEarth/trafficstyles/`: the in-car helpers (`launchGear`, `revGuard`, `turnLanes`,
  `topSpeed`, `turnSignals`, `warmEngine`, `winterDrive`), loaded into a car by the commands it is sent while it is one of ours, unloaded when it
  is given back, handed to hwTraffic, or the setting goes off.
- The window: **Ctrl+Alt+D** (`beamngEarth_trafficStylesWindow`, Options → Controls → Gameplay; free in the stock
  keyboard map and BeamNG.Earth's, checked by `test_keybinds`), imgui, as the add-on had it; only while the setting is
  on (off, the key only says where to switch it on).
- Its other settings stay in `settings/trafficDriverStyles.json` for now, so players of the add-on keep theirs.
- The traffic logger (`trafficDriverStyles/log_*.jsonl`) is off by default here; the window turns it on.

## Port status

Done (first stage, branch `feature/traffic-styles`):

1. The add-on's code as one built-in extension, its modules under `beamngEarth/trafficstyles/`.
2. The `trafficStyles` setting (Lua schema, the page's store, `ORDER`), `M.APPLY`, the modScript, the key.
3. The add-on's 575 checks as `mod/tests/test_trafficstyles*.lua`, passing under LuaJIT 2.1 (`tools/run_lua_tests.py`),
   with `test_scoping`, `test_settings` and `test_keybinds`.

Done (second stage, 2026-12-19): the add-on's work since the first stage, up to its 1.5 (dev merged in
first, 1501 commits): everything listed under *What it does* from *At traffic lights* on, with the add-on's tests for
it (`test_trafficstyles_{hwcompat,launchgear,revguard,seams,stopline,turnlanes,warmengine,winter}.lua`, and the new
checks in the others). Built in the same way as the first stage: the new game hooks (`onTrafficSignalsReset`, the
witness check in `onTrafficAction`) only while on; the yellow-light wrapper always taken out whole (`SIG.UNHOOK`), for
hwTraffic's cars and the API's guests too. Not taken over: the add-on's camera download page (offline here, as the
review asked).

Still to do, each its own step:

1. **Direct changes instead of runtime patches.** The add-on patches BeamNG.Earth from outside: it switches
   `speeding.ON` and `overtake` off, tunes navgraph constants (`earthTune`), wraps `gameplay_traffic.forceTeleport`,
   the active pool, `trafficUtils.finalizeSpawnPoint`, and asks for prompt tree-collision rebuilds. Built in, these
   become plain code in `navgraph.lua`, `speeding.lua`, `overtake.lua` and `trees.lua`.
2. **The push cap in `navgraph.launch`**, instead of capping the launch inside the vehicle afterwards; the lights'
   cycle kept by `navgraph.applySignals` itself instead of being put back after each reset.
3. **The settings page** instead of the imgui window (shares, lanes, cameras, mod cars), and the settings in
   `beamngEarth.json` with the rest.
4. **BeamMP.** Traffic is shared there; the styles are decided by the car's owner. Not checked with two players yet.
5. Testing in the game on the built-in version (so far only the add-on was driven, many hours, logged).
6. **Obstacle cost, measured** (the add-on, the same scan code; 2026-12-06, Moscow, 10 cars held, 2 min, wall clock
   via `os.clockhp`): the three looks (obstacle scan, stale trees, face-offs) run once per tick (~0.54 s) and took
   1.95 ms per tick on average (the obstacle scan alone 1.03 ms), 4.6 ms at worst; about 3.6 ms per second of game,
   all on one frame in ~30. The static rays are not the cost (~1.4 µs each, every caller in the game together
   ~1.3 ms per second): the Lua around them is. A Forest refresh or collision rebuild after an item is removed is not
   split out of these numbers.
   **Not measured yet**: the same on the built-in version, the share of respawns that crash, and how often an
   oncoming pass ends in a near miss.

## Testing

```text
python tools/run_lua_tests.py test_trafficstyles test_trafficstyles_styles test_trafficstyles_lanes \
  test_trafficstyles_modcars test_trafficstyles_obstacles test_trafficstyles_cameras test_trafficstyles_logger \
  test_trafficstyles_sighook test_trafficstyles_onoff test_trafficstyles_hwcompat test_trafficstyles_launchgear \
  test_trafficstyles_revguard test_trafficstyles_seams test_trafficstyles_stopline test_trafficstyles_turnlanes \
  test_trafficstyles_parked test_trafficstyles_topspec test_trafficstyles_topspeed test_trafficstyles_turnsignals test_trafficstyles_warmengine test_trafficstyles_winter test_scoping test_settings test_keybinds
```

On 2026-12-19 (dev merged, second stage) these all passed under LuaJIT 2.1 (Lupa): 1,166 checks in the 17
`test_trafficstyles*` files, `test_settings` 1,045, `test_scoping` 3, `test_keybinds` 3 (our map only: no game in the
checkout); `tools/check_locales.py` passes.

On 2026-12-03 these passed (LuaJIT 2.1). The whole Lua suite: 166 passed, 10 failed; the same 10 fail on the
unchanged dev branch in the same checkout (their game and server files are not in it).
On 2026-12-06, after the review fixes, every `mod/tests/test_*.lua` was run as `tools/run_lua_tests.py` runs it but
under Lua 5.3 (no LuaJIT or Lupa at hand): the nine `test_trafficstyles*` files and `test_keybinds` (against the stock
keyboard maps) pass; 46 others fail exactly as on the unchanged dev commit in the same sparse checkout (LuaJIT-only
calls such as `loadstring`, `setfenv`, `jit.util`, and files outside the checkout). `test_scoping` needs LuaJIT, so its
check was redone from `luac5.3 -l` listings: no global read of a file's own local. The camera tool's checks:
`python3 -m unittest server/tests/test_update_cameras.py`. Not yet re-run under LuaJIT 2.1.
