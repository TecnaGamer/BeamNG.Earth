# Invariants

The user's standing decisions on how the world is built. Read them before changing the 3D solve (`server/grade3d/`), the
grading (`server/grading.py`) or the builders (`server/roads.py`, `server/railways.py`, the tunnels, the decks).

- A change that would break one of them is wrong, whatever it measures. Report the conflict instead of working round
  it.
- Only the user adds, changes or retires an invariant. Each says when and where the user decided it.

## Building the world

1. **A tunnel's entrance stays where the map and the ground put it.**
   - **Plan:** it is at the OSM tunnel's entrance.
   - **Height:** the approach road's line at that point (the ground the approach reaches at the mouth), centred on the
     middle of the road. It is not the raw heightmap there, which at many portals is the hillside face the portal is
     cut into.
   - **Across:** it is horizontal, banked (cambered) only within the grading limits.
   - The solve, the tube, the mouth and the grading conform to it.
   - **Where the grade or curve laws can't reach it:** its height yields, as little as the laws need. The laws are not
     relaxed.
   - **The roads round a portal:** a tunnel passing under roads near its entrance is a junction with them (an
     overpass going into a tunnel, a hill road right above the mouth, as at Popoli).
     - The portal and its cut never cut into those roads.
     - The roads at ground level are held near their natural ground.
     - The tunnel is pushed around to clear them.
   - The user, 2026-12-03, #384: "tunnel entrance height and position in 3d doesn't move from the intersection of osm
     tunnel entrance and the points on the heightmap it sits, centered in the middle, and horizontal, with possibility
     of cambering within the grading limits".
   - On the height, the user chose the approach line and added: "careful, place with popoli have overpass into tunnel,
     and right above the tunnel there's a hill road. we need to make sure the portal doesn't cut into other nearby
     roads. they should all be part of a junction, since the tunnel cross them underneath, so in theory it should be
     part of the weighting holding ground level roads near to natural ground level and pushing the tunnel around to
     deconflict".
   - On the laws, the user chose "entrance yields".
   - **Where the heightmap at a mouth reads a cliff, not the road** (Casagranda, #386): the ground roads round it,
     its approach included, stay near their ground, and the entrance's height gives way. Its plan position still never
     moves. The user, 2026-12-04, #436: "if cliffs entrance height give way".
2. **The solve decides where roads and railways go, and the earth conforms to it, never the other way.**
   - The solve takes control of road and rail to make overpasses, tunnels and roads drivable.
   - The user's SOP: "the solver takes control of road / rail solutions to make overpass/tunnel/roads driveable ...
     earth conform to where the solver decides road to go not the other way around".
3. **A road that is neither an overpass nor a tunnel stays at ground level.**
   - It may be pushed around in plan to solve a junction.
   - It is not dug under its ground, nor lifted off it, to make room for another structure.
   - It may follow its own terrain: its grade and curve limits are no stricter than its terrain's own, read over the
     drivability measure's 5 m chord. The real road is drivable as built. On a deck, in a tunnel, or stacked over or
     under another line, its class's laws hold. A major road keeps the 0.20 g drive law whatever its terrain.
   - The user's SOP: "non overpass tunnel stay at ground level but can be pushed around to solve a junction".
   - The user approved the terrain rule on 2026-12-04, through the coordinator, on #321. The occasion was Plymouth's
     Normandy Hill, a street climbing 14.5 % over a railway. Held to its class's 11.2 % grade and 193 m curve, it sank
     3.7 m into its hill, and the side streets joining it went with it.
4. **Cuts may spawn walls, and the earth behind a wall never shows through it.**
   - Earth cut to make room for a road may stand behind a retaining wall.
   - The cut is deep enough that the earth never shows through the wall.
   - The user's SOP: "earth cutting to make space for roads can spawn walls. cut earth enough so that it doesn't show
     trough the wall".
5. **A bridge lands where OSM says it lands.**
   - The road meeting it takes its height at the junction, then rises or falls back from it, within its grade limits,
     until it meets the ground.
   - The earth is filled (or cut) under that road.
   - Roads passing under or beside cut the fill back with walls, so the earthwork never reaches their lanes.
   - The user, 2026-12-03, #261: "the bridge lands where osm say it land, but we can raise land (under grade
     restriction so it gradualy raise backward from the junction until it meet the actual ground height) then
     earthwork fill underneath the road, and road that pass under clean these earthwork with walls so the earthwork
     doesn't ruin near or crossing roads".
10. **A car park's roads are built as a car park is, not as a road.**
    - A car park's roads are its aisles (`service=parking_aisle`) and its service roads inside a car park with
      storeys (`parking=multi-storey`, or `building:levels` of 2 or more on the parking area). Where no maxheight is
      tagged, they have a car's storey of headroom: 2.3 m (`roads.CAR_PARK_HEADROOM_M`), not a truck's. The vans
      and trucks a car park serves park on its roof.
    - Its ramps meet its floors on vertical curves of 15 m (`roads.CAR_PARK_CURVE_M`), not a road's 60 m.
    - The structure under a storey is its floor slab, 0.35 m (`roads.CAR_PARK_SLAB_M`), not a bridge's girders.
    - The real one: Barcelona's car park at Carrer de Santander 67-69 (El Bon Pastor) has two levels and a roof
      deck, with straight external ramps of about 50 m along its sides. The Spanish car park ordinances give 2.20 m
      of headroom, ramps of at most 16 % (12 % curved), and a ramp meeting its floor slab on a vertical curve of
      radius over 15 m (Valencia's ordinance, art. 12).
    - The user, 2026-12-04, #318: "a car-park aisle with no maxheight gets a car's storey of headroom, not a
      truck's"; on the curve and the slab, "4 ok".

## Working on it

6. **Principled rules only.**
   - No special case for one site.
   - No fallback, alternative, switch or second path.
   - No duplicate or prototype files.
   - A contradiction between rules, or between a rule and a test, goes to the agent that started you (the
     coordinator). Never relax a rule or a test on your own.
   - The coordinator decides it and records the decision on the issue. It brings the user only a case that leaves the
     game undriveable, where the approach has to be decided. Invariants stay the user's alone.
   - The user, 2026-12-04: "don't bring me a number of low stake decisions you know what I want bring me when
     something result in undriveable in game situations where a decision on the approach need to be made".
7. **No drivability site gets worse.**
   - A change merges at `server/tests/drivability.py` 0 worse against the baseline. The exceptions are items accepted by
     name and written on the pull request. The coordinator accepts an item that stays driveable in game. An item that
     leaves the road undriveable goes to the user (item 6).
   - The baseline moves only in its own pull request (`CLAUDE.md`).
   - **Merge fast:** every piece of work that is 0 worse is split out and merged at once, so the other agents build
     and test on it. A branch doesn't hold its regression-free parts back to land as one whole. The user, 2026-12-04,
     #436: "as a rule do all merge without regression as fast as possible so other agent can test on them".
8. **These are real roads, so look at the real one.**
   - When a place is unclear (a portal, a junction's levels, a wall, a lane layout), check what it looks like in the
     real world (aerial imagery, street-level photos, published drawings) before deciding what the rule should make
     of it.
   - The user, 2026-12-03: "these are real road, so we can check what they look like in the real world".
   - A worse item or a new law brought for a decision comes with that check: what the real road there
     looks like, and whether the old or the new answer is closer to it (#436).
9. **The default flags are no longer held at v1.3.1.**
   - Upstream's rule "the default flags are exactly v1.3.1; everything new sits behind a flag" does not hold in this
     fork.
   - The user, 2026-12-03, #261: "yeah retire that".
11. **Which harness an agent runs on.**
    - Never use codex.
    - zai (the pi harness, model GLM 5.4) may be used for read-only investigations only: it reads and reports, and
      never edits, commits or merges.
    - Spend tokens sparingly: the plan is nearly used up.
    - The user, 2026-12-04, #531: "Don't waste tokens we almost out. Dont touch codex but you can use zai for read only
      investigations"; "Zai = Pi/glm 5.4".
