# Hybrid road traffic

Experimental and off by default: while it is off, nothing of it is loaded and no car is converted. In single player, enable **World > Hybrid road traffic** in Earth settings. The real car shapes appear after the next start of the app; until then the cars are simple silhouettes. Enable roads and the server road graph. No other traffic add-on or user-generated model cache is required. Start with stock traffic off to make testing easier. When BeamMP is active this system stays off.

## How it works

Earth draws lightweight cars on its live road graph. Each driver selects an onward link, observes the driving side, slows for curves, follows other cars and reads traffic light actions from the loaded map. Local junction priority is approximate. Cars on a retained directed link keep their progress when Earth installs a new graph. The physical pool uses the same vehicle configurations as the moving visual fleet.

The total limit includes both moving visual and physical cars. Adaptive Traffic can lower the active count. Living Cities varies demand and vehicle mix by game time and road density. Mapped parking uses a separate visual budget and yields to the game's parking system. Sliders reload traffic together after a short delay.

While stopped, wait for the physical pool to load. A moving player can reuse a compatible slot, including one reclaimed from a departing car. The handoff accounts for the car's reference point and starts the body and wheels at road speed. A single guarded check can restore the initial speed if activation immediately zeroes it. AI then chooses the route. Physics requires a suitable road, loaded collision, a clear space and an available matching vehicle. Cars remaining visual have no collisions, including parked cars. The silhouettes are approximations and can differ in appearance at a handoff.

## Traffic vehicles

Choose **World > Traffic vehicles**. BeamNG is the default. Agent Traffic selects compatible cars from the installed mod. Mixed balances the two sources across physical slots. With one slot only one moving model can be promoted. Set the physical limit to zero to see the full visual selection. Parking uses the same source.

Enable Agent Traffic in the mod manager, close the game, then run the Earth server normally. It looks for `mods/repo/agent_traffic_mod.zip` in the BeamNG.drive user folder. The first launch with the mod enabled and Hybrid road traffic on prepares up to 18 selected configurations from three vehicle families, even when BeamNG is selected. This lets you change the source in game. The local cache lives under `temp/beamngEarth/shapes/ambient_agent/`. Keep it out of source control and releases.

Switch sources while stopped. The change clears the old fleet and preloads the new one once stationary. The total traffic and physics limits are shared. Earth uses Agent vehicles directly and does not start the mod's own traffic tool. Avoid spawning a second fleet with that tool. If no supported cars are available Earth uses BeamNG cars. Restart the server and game after installing, updating or enabling the ZIP.

## Frame budget and compatibility

The core schedules traffic after nearby roads and before distant terrain. Once the fleet is running, cars advance on every simulation frame, with a 0.1 second limit on a single step. Pausing stops motion. The governor accounts for movement separately and can defer road graph updates, population changes, surface probes, detail selection and new vehicle loads. These tasks request time at most 60 times per second. Existing vehicles can still change between visual and physical modes. Disabling traffic releases the fleet immediately.

The wheel and beam selection keeps up to 16 nearby cars, refreshed every 0.1 seconds of simulation. Cars ahead of the camera update their visual poses every simulation frame. Cars more than 80 metres behind the camera update their poses every third frame. The lane position and physical handoff logic continue to use the current simulated positions. Adaptive Traffic uses Earth's time factor once. Living Cities supplies its own daily density curve only when there is no adaptive profile.

Build 800 supports a separate Ghost Traffic extension. While that extension is preparing or running its fleet, Earth suspends its own hybrid traffic. Agent Traffic is a vehicle source and can stay enabled.

## Assets

The nearest detail keeps every selected triangle, with separate positions, normals and UVs at seams. Only the two more distant levels use spatial clustering. The second cache recipe replaces version 1 automatically after a normal restart.

With Hybrid road traffic switched on in the saved settings, `start.py` (when its Python has numpy) and the launcher (with the game closed) prepare eight stock vehicle configurations. The first run reads the installed game's `content/vehicles/simple_traffic.zip`. Earth selects rest-state body parts from each driving configuration, fits the corresponding parked wheels at the suspension offsets, and compiles three visual detail levels. Cars with wheel animation use a separate body and two rotating axle pairs. Parked cars and the other moving cars use one combined shape each.

The game installation stays read-only. Compiled shapes and their manifest are local to the player under `temp/beamngEarth/shapes/ambient_stock/` in the user folder. Exclude that entire folder from uploads and PRs. The launcher checks the archive inventory, generator version and output hashes on subsequent starts. If game detection fails, set `BEAMNG_DIR` to the game root or put its path on one line in `settings/beamngEarth/ambient-game-dir.txt` in the user folder.

The fallback silhouettes and materials can be regenerated with `python tools/build_ambient_cars.py` without a game installation. Earth uses these when the cache is missing or unsupported. Local mesh simplification, fixed lighting materials, missing animated props and the physical suspension can still cause visible differences during conversion.

## Verification

Visual drivers select a route ahead across short links. The lane centre follows a cubic curve through each bend, with distance sampled along the curve. Curvature limits speed through the exit. Vehicles brake before entry and resume their own pace afterward. Driver response delays, following distance, simple yield rules at lane reductions and emergency braking for cut-ins apply to visual drivers. Cars with physics use the game's traffic AI. Run `python tools/run_lua_tests.py test_trafficcurves` for isolated turn, stop, merge and queue tests.

Run `python tools/run_lua_tests.py test_ambientcars test_ghosttraffic test_navgraph test_parking test_collisionfoci test_settings` from the repository root. These offline tests use simulated engine interfaces.

Run `python tools/run_lua_tests.py test_stockcars test_ambientcars test_hybridbudget test_ghosttraffic test_trafficcurves` for shape selection, wheel animation and fallback tests. To include actual geometry validation, set `BEAMNG_DIR` and run `python -m unittest server.tests.test_ambientstock` with the server dependencies and native module available.

For an in-game check, start with a fresh user folder, launch the server and enter a town. Inspect `dump(beamngEarth_ghosttraffic.stats())` in the GE console. With BeamNG selected expect `nativeModels = 8`. With Agent Traffic selected check `agentModels` for the number of compatible cars. Zero indicates fallback rendering.

1. Check shapes, wheel direction and ground clearance in daylight, then headlights after dark. Check both driving sides.
2. Stop until the pool fills. Pass a moving vehicle. Watch speed, colour and position at conversion. Watch the loads counter remain steady while reuses increases during a drive.
3. Lower the physical limit to zero and confirm visual traffic continues. Check Adaptive Traffic, parked cars and Living Cities separately.
4. Cross a streamed graph boundary and a world origin shift. Teleport to a new area. Check that old lights and cars disappear.
5. Take control of a traffic vehicle, then disable traffic. Confirm that the occupied vehicle remains.

For performance comparisons disable Hybrid road traffic for the zero-car pass. A physical limit of zero keeps visual cars enabled. For the other passes set the total to 50 and 200, hold the source and physical limit constant, and disable Adaptive Traffic and Living Cities to keep the target fixed. Check the actual count with `ghosts + real` in the stats. The `motionFrames` counter tracks motion steps. The `updates` and `deferred` counters track granted and refused maintenance requests, respectively.
