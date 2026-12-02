# 3D solve: design constraints

The rules the 3D solve (`server/grade3d`) is held to. Check every change against this page before writing it. A change that needs a rule here to move gets the user's decision first and an update here, never a quiet exception in code.

Where a rule was decided is given in brackets: an issue number, or the user's own words.

## 1. Goal

A drivable world: every block of road has heights, and none of them contradicts the map. A block with no answer leaves its roads with no heights, so the game shows no roads there. That is a failure, not an acceptable outcome. The user: "you're responsible to give me a driveable world" (#135).

**The solve is the decision; the build only realises it.** The user: "the solver is the decision" (#154). Every height a car or a train drives on is the solve's:
- a road on the ground: its solved line, tilted by its bank, across its whole carriageway;
- a deck, a tunnel's floor: their solved profiles;
- a track: its solved bed.

The build decides no height. It grades the terrain between roads only: the slopes from a road's edge to the ground or to the next road's edge. Where the build cannot show what the solve gave, the fault is in the solve's model, not a case for the build to settle. Example: two surfaces at different heights overlapping in plan (#155).

#153 measured how far the build was from this: 84 % of the drivability points were added by the build on top of solved lines that were fine, and 11 % were in the solved lines.

## 2. Process rules

These apply to every change.

- **The data is read right; the laws are never eased.** When a block has no answer, the cause is how the input was built from the map, until shown otherwise. The user: "no special cases this isn't that complicated we just need to be careful with how data is processed" (#117).
- **Contradictions are reported, never relaxed.** No penalty in place of a hard law, no clearance dropped because it does not fit, no retry with looser laws (#119).
- **No special cases.** No rule keyed on a place, a way id, a road name or a single tag combination seen at one site. A rule says what a kind of map data means, and holds everywhere.
- **No fallbacks, no alternatives, no switches, no second path.** One solve. If it has no answer, it stops and names where: the block, its region and its place (#210). The user: "I specifically asked no alternatives and no fallbacks" (#119).
  - The contradiction itself is searched on the test and eval side, never where a player waits for the ground: `grade3d.region.conflict`, `server/evals/block_conflict.py`, a drivability site's failure and the eval's `conflict.log`. The search solves the block again and again: a Boston block's ground waited 4 min for it, against 30 s for its neighbour's whole solve (#206). The user: "log the general problem area the player is in the error, and we search the problem on our test/eval side" (#210).
  - A block has one owner: the first process to claim it solves it, and every other process waits for its answer (#210).
- **No duplicate or prototype files** in the repository, and no work kept in side folders. Changes go in place, in a worktree, through a pull request.
- **Every rule is measured** before it merges:
  - on the failing blocks (their irreducible core, `core_classify`);
  - on drivability against the baseline;
  - on the junction eval.

  A rule that does not change the result is not merged.

## 3. What is known and hard

The map gives these; the solve must meet every one exactly (#119).

1. **Joins.** Roads the map joins meet at one height. A join is a map node both roads share, at that node's place (#119), never two lines merely lying near each other.
   - Joins come from the node graph alone (#142): two roads meet at every map node they share, and nowhere else. Geometry only places the meeting on each line. Two parts of one way meet end to end (one road going on), and a road with no known nodes (a busway the OpenStreetMap import adds) meets where a point of its line lies on the other's within 5 cm.
   - A track's way is its own, as a road's is (#201). Every track was read as the one way "rail", so any two tracks' ends within 2.5 m of each other were "two parts of one way". At Saint-Denis a dead-end stub of the line under a yard's bridges ends 1.5 m from the end of a bridge track over it, with no node of both: joined to it, the lower line was held at the bridges' height 5 m from where two other bridges cross 7.83 m over it, and its block had no answer. At Südtiroler Platz two tram tracks leaving one switch were joined again 28 m on, where their bridges start 1.5 m apart.
   - The node's place is where the lines meet within 6 m (`NODE_M`) of where each places it: an end of one on the other there, else the lines' nearest approach. The node positions come from the map's connector fractions, which can place one node metres apart on two short ways (#135). A node of both whose lines do not come within 2.5 m by it is no join, and is logged.
   - A contact within 6 m of a join along both lines is that join, drawn (Perth: two streets leaving one node drawn 2 m apart, crossing 2.8 m on).
   - Every other contact is a crossing: the lines crossing in plan, or an end lying on the other's line (a touch). A touch is dropped where the same road, going on, crosses that line there (one contact found from two pieces), or where the road changes level against the other at that end (Porte Maillot's two portals side by side).
2. **Clearances.** Where two roads cross at different levels, the upper clears the lower by at least its headroom plus the upper's structure (`gradeshapes.clearance_need`):
   - The headroom is the lower road's mapped `maxheight` where it has one. A car park aisle (`service=parking_aisle`, Overture's subclass `parking_aisle`) without a sign has a car's 2.3 m (the user, #135: car parks are signed 2.0–2.3 m). Otherwise 4.0 m for a road and 6.0 m for a track. Each gets a 0.15 m margin on top.
   - The structure is a deck's depth by its span, a rail deck's 1.68 m, or a tunnel's 1.0 m cover.
3. **Roads are volumes.** The user (#155): "the proper way would be to have a volume width as the road tall 4 mt and check on intersection where the volume is violated that the intersection clear the given max height + deck height (so it creates a correct passable tunnel for car under that max height)".
   - **The volume:** as wide as what drives on it, and as tall as its headroom (rule 2). `Member.lane`: a road's travel lanes (`roads.travel_width`): its carriageway less its shoulders, edge strips and parking lanes (`roads.lane_layout`, the width its lanes are painted on and the AI drives), and where the map counts its lanes at most that many of its class's lanes. A mapped width its lanes cannot use is not theirs: Boston's Bowker ramps, two lanes tagged 33.5 m (110 ft, the overpass's), held a ramp and a track 9 m beside them 6.35 m under them (score 106.6 → 129.4). A track's train is 3.15 m.
   - **What is over what:** the map's levels (rule 2's order; the user: "if they are not on the same level"). Barcelona's trench is a road at `layer=-1` with its side streets at 0 and a bridge at 1.
   - **Where two volumes at two levels intersect in plan,** the upper clears the lower by its headroom and its structure, across the whole intersection (`samples.volumes`), not only where centre lines cross. As at a crossing, none where the map joins the two places too near to part them ("joined", "merge", "open").
   - **Two roads at one level get no constraint.** A rule of equal heights wherever two strips overlap at one level, tried first, was not the user's and contradicted the map: 25 of 30 drivability sites had a block with no answer, every portal or bridge end the map draws inside the other road's shoulders (the A5's underpass, 9 m from the motorway's line) was asked to be at its height (#155).
   - **Widths with shoulders** held twin tracks 3.4 m apart over each other wherever one was on its own bridge (Compiègne, 16 of 30 sites with no answer). A train's 3.15 m misses its twin.
   - **A road's shoulders are not its volume.** The user: "we should probably ignore shoulder for this, then reconstruct where a shoulder is even possible, and skip adding shoulder where it isn't" (#155). With them (3 m each side on a motorway, 1.75 m on a ramp) seven sites had a block with no answer, every one two things side by side, none over the other:
     - Mount Henry Bridge: the tracks share the southbound freeway's deck, 9 to 11.5 m from its line, inside its 18 m;
     - Tonkin Highway at Morley Drive: the median's tracks on bridges beside the carriageways', 5.2 m from one;
     - Porte Maillot: a ramp split into two tubes side by side, 3.4 m apart at their portals;
     - Prague, Spořilovská: a road split on its bridge, its two ramps leaving it 5.3 m apart;
     - Bologna, Pertini: a trench beside the side street it splits from;
     - Boston, Bowker: two ramps on bridges side by side, merging.
   - Where a shoulder can be built at all is reconstructed after the solve (section 4, #161).
   - **One order per overlap** (`samples.volumes`, the user agreed, #155). One stretch where two roads' volumes overlap, at any level, holds one order. Where the map's levels ask each over the other on it, the two are side by side, their structures' ends a few metres apart along them, and none of its pairs holds a clearance ("beside"). Porte Maillot's two tubes, portals 3.4 m apart and 1 m apart along the road, were each asked 5.15 m over the other. A road stacked over another keeps one order, and its clearance.
   - **A sample's pair is the other road's nearest sample, whatever its level** (`samples.volumes`, #155). If that nearest sample is at the same level, there is no pair. Perth: a ramp and a primary road leave one node and part, each onto a bridge of its own over the freeway. A sample of the primary still on its ground lay 4.6 m from the ramp's line, between the ramp's last ground sample and its first deck sample. With the same-level pairs dropped first, it was paired with the deck sample, and the ramp was asked to be 5.05 m over it, 2 m from its own abutment. (A road's nearest samples of itself are its neighbours, so a road's pairs with itself are at two levels only: a helix's turns.)
4. **Grading laws.** Each road keeps its class's maximum grade and minimum vertical curve. A major road's vertical curve is the one it is driven over at its class's driving speed (`laws.DRIVE_KMH`, at most 0.2 g of lift). Each stretch is held to the laws of the road it is on, not to those of the fastest road its path joins (#133).

## 4. What is reconstructed

**The earthwork** is each road's height off the terrain (its cut or fill). The heightmap does not show it; it is rebuilt from the constraints above (#119).

**The cost:** least earthwork. It is linear (|z − terrain| × length × width), weighted by (speed / 50 km/h)². The user: "the higher the speed, the least it should move" (#119).
- Decks and tunnels cost nothing.
- Stacked samples cost nothing: where two lines cross at two levels, the heightmap has one height and does not say whose.
- Ties are broken in two tiers (`solve.TIE`, `solve.TIE_FREE`):
  - Among answers of one earthwork, the one whose grades change least.
  - Among those, a **free piece** sits with its mean height nearest its ground's (`solve._free`; the user agreed, #155). A free piece is a set of paths the map's joins hold together, all decks and tunnels, so no earthwork puts it at a height. A street mapped as an 80 m tunnel under a deck, joined to nothing, came out at whatever vertex HiGHS reached: 5.2 m (an open trench under the 8 m marsh), then 0.0 m (8 m down, a tube) once four rows were added elsewhere. It now sits as near its ground as the deck's clearance lets it.

**Away from structures a road lies on the ground.** The user: "earthworks are to meet non ground layers" (#119).

**A junction's ground is one ground** (`samples.shared_ground`, `problem.shared`, #230). The user: "road leading to junctions should not be fixed separatedly we should expand junction ground road grading, up to a distance variable depending on grade and movement on the ground connection node".
- Two roads on the ground that the map joins leave their node side by side. While their travel lanes overlap (their lines nearer than their two lanes' half widths) they are one pavement, and one pavement holds one height at a place.
- **The grade:** a sample of one road and the other's line beside it may differ by `JUNCTION_GRADE` (4 %) times the distance between them, the pavement leaning that much. More than that is earth moved between the two, and costs as earthwork does: its length times the width the lanes share, at the faster road's speed. It is a cost, never a constraint, so no block can lose its answer to it.
- **The distance:** each road is on the junction's ground as far from the node as their lanes overlap. Arms that part slowly share it for longer; a side road square to its road leaves it at that road's lane edge.
- **Only ground that reaches the node as ground.** A deck or a tunnel leaving a node is made to leave the ground. The ground beyond a deck is not its node's.
- **By the lanes, not the built width.** A member's built width (`Member.half`, `core`) includes its graded core.
- Before, the arms were joined at the node and nothing else. At Bologna a slip road and the trunk going into a tunnel were 0.37 m apart 4.8 m from each other.
- Measured (drivability, total against the baseline's 630.8; the build's line rule below alone gives 547.4):
  - With tunnels and decks in it: DC's Capitol Crossing motorway stayed at street level past its portal, a 9.6 m step.
  - By the built width, 535.5: Prague 22.5 against 20.4 and Storrow 23.4 against 18.7. At Prague two decks meet at one node and their ground approaches, 35 m back, were held to each other. At Storrow a slip road's core is mapped 16 m wide for 2.4 m of lanes, and the trunk at the foot of its 3.8 m bank was held to it for 200 m.
  - By the built width, on ground that reaches the node: 529.5, Storrow still 23.4.
  - **By the overlapping lanes, on ground that reaches the node: 534.3.** Kept. Against the line rule alone: Kawazu 0.0 from 4.2, Rautenweg 21.2 from 25.3, Südtiroler 31.3 from 34.9; Porte Maillot AX 46.0 from 44.0.
- Where a hard law holds the roads apart the cost is paid and nothing moves: at the Porte Maillot a link drops 11 % from its road square to it, onto its bridge.

**The shoulders that fit** (`grade3d.shoulders`, step 10, #161). The user: "reconstruct where a shoulder is even possible, and skip adding shoulder where it isn't". After the solve, each side has its own shoulder (the user's two choices on #161).
- Outside its travel lanes a road has a band on each side out to the half width it is built to (`shoulders.built`: `Member.core`, a road on the ground's graded core, else `Member.half`). The band holds a paved shoulder or edge strip, parking, the flat verge, a sidewalk; a track has its ballast.
- **The band fits as far out as nothing else holds that place at its height.** Going out from its travel edge square to its line, it may meet another road's or track's travel lanes where the two hold the same height:
  - a deck holds its slab under its road and its headroom over it;
  - a tunnel holds its headroom and its roof;
  - a road or a track on the ground holds the earth under it as well, except a tube bored under it below its roof.
- A deck that clears the road beside it does not hold it. A road's band under a deck, or a deck's band over a road, stays whole.
- **Where they meet,** the room between the two travel edges is shared by the two bands, each in proportion to its own width.
- **Two roads on the ground at other levels** (more than `WALL_CUT_M` apart in height) meet at a wall. The wall's band behind its face (`shoulders.wall_band`: `WALL_FLAT_M + WALL_T_M`, the ground flat at the lower road's level, then its climb) is the lower road's. It is kept whole, and the two bands share the rest of the room. With less room than the band, neither has a band and the wall stands over their lanes alike. The user's choice on #169, "Wall in lower road's band": the higher road's asphalt had run over the wall's top, a 15 cm ledge before a 2 m drop. At Bowker, motorway aa8443a9 at 4.2 m was drawn 8.11 m out from its centre, beside one at 1.9 m, while its own level ended at 7.25 m.
- **A road's own path, where it goes on, never cuts its band.** Within the two half widths along the path, the next way's lanes are its own road's. Another path, or the same path further along (a hairpin's other leg), does cut it.
- Where a height is unknown, the band is whole.
- **Measured at the 30 drivability sites** (#161) before the fit, away from junctions:
  - motorways side by side at one level on narrow medians, 5.6 km of road side;
  - roads beside tracks, 1.9 km (Mount Henry's rail deck in the median: 0.1–2.7 m of room for 3 m);
  - roads beside roads at another level, 3.8 km;
  - town streets side by side, 9.5 km.
- **What the builders read is each side's narrowing,** not an edge. `cell_profiles` gives each piece, left and right of its own direction, what its band is narrowed by (`shoulders.narrowing`: built less the edge). The grader reads it with `_shape_narrow_at`, as it reads heights with `_shape_at`.
  - Each builder takes the narrowing off the width it builds.
  - Why: two cells can disagree on one road's width. At Torbole one way is 8.6 m wide in one cell and 10 m in the next. The solve's member is one copy's, along the whole region. With an edge, the 10 m road lost 0.7 m with nothing beside it.
- **The builders, one group per PR:**
  - **Decks** (`roads.NARROW_HOOK`, `cut_fn`, `_deck_body`): the slab, its parapets and its sidewalks follow each side's edge. The lanes and their lines stay on the road's own line. A deck part narrowed on a side keeps no shared junction surface, as a tapered or shifted part does not. Mount Henry's freeway decks lose 2.3 and 2.9 m of their 3 m on the side the rail deck is on, along their whole length.
  - **Level walls** (`grading.level_boundary`, `level_walls`, `_Planner._plan_edges`; `roads._level_faces`): two roads side by side at other levels meet at the lower road's edge as built, each road's core less its narrowing. The wall's band behind it is the lower road's too; the higher road's ground starts at the band's back, where its fall is (#169). Where they overlap all the same, the lower road's edge and band stand as deep in the higher road's edge as its edge in theirs. It was the line as deep in one carriageway as in the other: a road mapped wide put it in the other road's lanes.
    - A level wall's top reaches over its band and no further (`retaining_walls`): it had run on over the higher road's asphalt.
    - The 30 sites have the same level-wall faces as before (Storrow / Mass Ave has 4 more), moved by 0 to 0.96 m on average per site.
    - Bowker: the overpass approach, mapped 24.4 m wide with 3.3 m of lanes each side, runs 6.6 m over Storrow Drive's motorway, 7.2 m from its line. The wall stood 3.0 m from the motorway's centre, 5 m into its 8 m of lanes. It now stands at 7.56 m, where their lanes overlap in plan.
    - Storrow / Mass Ave: beside a trunk mapped 30.5 m wide, the wall stood on the lower trunk's centre line. It now stands at 4.05 m, outside its 2.5 m of lanes.
  - **The carriageway on the ground** (`roads.cut_fn`, `cut_line`): the user's decision on Bowker, "Paint first, then merge".
    - Each side of the carriageway is cut by its narrowing less the band's part outside the carriageway (the core's flat verge past it). A deck has no verge, so its cut is the whole narrowing. The line moves by half the difference of the two cuts, and the half width shrinks by half their sum.
    - On the ground each side is also cut to where the grading ends the road's own ground (`grading._ground_ends`, read by `_narrow_hook`). Every `Plan.cut` line means that: a level wall's face, the higher road's fall behind the wall's band, a cutting's wall, an abutment's. The paint, the walls and drivability read the very line the terrain is laid to. The grading's line holds per 4 m plan segment, and the solve's edge can change several metres within that: at Bowker 64dc338c the drawn edge stood 1.9 m past the ground's line.
    - The cut is drawn in the ground's physics paint (`surface.paint_roads`), its photo paint (`paintlist._build_roads`), and the dirt and gravel strips (`_surface_pieces`) and other carriageway ribbons (`build_tile`).
    - A paint part drawn with the fit is cached apart from one drawn without it (`roads.fit_known`).
    - Drivability lays each side's wheel track 0.8 m inside that side's drawn edge.
    - A cut side's gutter, curb and sidewalks follow its drawn edge (`roads.extras`). Its edge line stays where it was
      until the cut reaches it, then keeps `EDGE_LINE`'s inset from the drawn edge. The centre and lane lines stay.
    - Each caller asks only for the segments it draws (a tile, a painted square and 40 m round it, a drivability
      site): a long road's whole line had the solve read in every cell it runs through.
  - **The ground's one line** (#173, after the user's "Merge, then cores" on #170; merged in #175 and #179): the solved surface under a road (`lane_surface`, #154) ends each side at the road's `Plan.cut` line, as `gradebins` caps its core there (`hs = min(h, cwall)`) and the paint ends there (`_ground_ends`). Beside a plan, inside its line, the point is the road's own ahead of any deeper core (`LANE_HELD`): round a bend between two of its segments too (the pack's links), past the plan's ends not.
    - Before, `lane_surface` read the mapped cores only. At Vienna's S1 Breitenleer (ca3467d7) the primary 90d1d708, 6 m higher, has a 7.15 m mapped core against the S1's 5.93 m. Its core was the deeper from 2.61 m off the S1's centre, so its surface took the S1's lanes there at full share: a 6 m step at the drawn track. One of the primary's two plans there holds no line at all.
    - Measured against 743.1 (main 13cf93f):
      - **The kernel reading each side's core as built** (the solve's narrowing in `Plan.cut` columns 8–11, kernel 645): 819.0. Not kept. Between two roads at one level the narrowed cores left a strip neither held: the A20's two carriageways, 10.67 m apart on one embankment, narrowed to 5.34 m each, a 9.5 m pit. At crossings the overlap law handed a lower road the upper road's lanes near their narrowed edge. Toward a road at another level the line already caps the core, so the narrowing added nothing.
      - **The surface ending at the line, the deeper core deciding:** 765.5. With its core ending at its line, a road's depth in its own lanes fell below a road at another level with no line there: Bowker's motorway gave way inside its lanes, a 5.1 m step.
      - **The line holding the points beside it:** 729.7; held round past a plan's end too, it lifted the road under a bridge to the deck's approach at Prague 924 and the A61 (5 to 7 m). Beside the segment only: **718.6**, 11 sites better (Porte Maillot −24.1, Storrow −20.2, Breitenleer −6.9, Südtiroler −4.3), 10 worse.
    - Measured against 718.6 (#174):
      - **Held round a bend between two segments of a plan** (#179): **710.1**. Beside one segment only, the outside of every bend was no line's: Porte Maillot AX's 7.35 m step and Kennedy's.
      - **A line holding only against roads running beside it** (within `CORRIDOR_ANG_DEG`, not crossing it): 725.4. Not kept.
    - At Prague 924 the trunk's plan runs on to its bridge's start, over the secondary passing under it at 50°; its line holds the secondary's lanes 5.5 m lower: a 5.8 m step. The deck as mapped ends square across the trunk, inside the secondary's lanes: the bridge skew (section 5, #182).
  - Still to come: the tunnels' tubes.

### How the build realises the solve

- **Under a road's carriageway the ground is its solved surface** (`grading.lane_surface`, #154). That is its solved line, tilted by its bank, out to its carriageway's half width, whatever the grading round it did there. Over the shoulder (to the core's half width, round past its ends as the grading's core) the grading takes over.
- **Where carriageways overlap**, each point is the road's whose core it lies deepest in. That splits the overlap at its middle, whichever road is higher.
  - Roads at that road's level (within the least headroom, a car park aisle's 2.3 m and its margin) blend: the ground goes from one to the other across the overlap, so it has no ledge. The solve leaves roads at one level free of each other (section 3).
  - A road at another level gives way: one terrain cannot hold two levels. Where their volumes intersect the solve holds them apart (section 3); the step is where they meet.
  - **Each road's own line keeps its solved height** (`grading._lane_pick`, #230). A road's weight in the blend is its depth in its core over its distance from its line: on a road's line the others weigh nothing, and between two lines the ground leans from one to the other. By depth alone a road's line lay between its height and its neighbour's: at Bologna a slip road 4.8 m from a trench had its centre line 0.23 m under its solved height, and came back to it where the trench's core ended. Measured: 547.4 against 630.8. By the square of the distance (level across each line) the lean half way is 2.6 times as steep: not kept.
  - **A covered tunnel's section in the open holds its floor** (`Plan.tunnel_section`, #229). It was left out, so a ramp forking from the trench before the Porte Maillot's portal had the floor as its ground, 9 to 11 cm under it at the portal. It holds beside its line only, never round past its ends (Casagranda: its last height stood the ground 0.6 m over the deck its road comes off). Where another road lies at another level it gives way, however deep in its core the point is: a street on the trench's cover (Porte Maillot, DC, Mooslacken: 7 to 14 m steps otherwise).
  - Measured (#154): against main's 933.1, letting the higher surface win instead scored 836.7, and this rule 827.7.
- **The ground is nowhere over a deck's road** (`grading.under_decks`, #195; the user: "sometime the road graded solution cut below ground level, ground need to be lowered when that happens"). A deck costs the solve no earthwork, so it may run through a rise of the ground, and no plan grades under a deck.
  - The ground under each deck the solve laid is at most 0.1 m under its top. That holds across its slab and 1.5 m past its sides, and the ground rises again beside it at 1 in 2, as a cutting's side. Past its ends the road it goes on into is graded by its own plan; only the gap to a deck it goes on into is under it too.
  - The deck's structure may lie in the ground, as it does at every abutment. Lowering the ground under the whole structure (the bridge rewrite's G5, `roadsys` ceil.rs) also digs a pit under each deck's ends on flat ground: tried and not kept, nobody asked for it.
  - It is 0.1 m and no deeper because a road on the ground drives on the terrain: a lattice square dug deeper where the deck leaves the road is a pothole before the deck.
  - Each carriageway on the ground keeps its solved surface (`lane_surface`, applied after). The rule holds over a covered tube too, as a road crossing over the tube keeps its own cutting there: the solve holds the deck clear of the tube's roof.
  - **Past its end, a road's ground is no higher than the top of the deck it goes on into** (`lane_surface`, `joined_tops`, #235; the user: "bit of earth leakage over road"). Beside its line a road's ground is its solved surface. Round past its end it has no solved line: its last height goes on, as far as its core is wide.
    - That round end lay under the first metres of the deck the road goes on into, at the road's last height. Where the deck falls away from the road, it stood over the deck's asphalt. On Mount Fuji's Subaru Line (35.39279 N 138.72339 E) a deck falls at 10 % from its road: a half circle of earth 5 m across, 0.42 m high 4 m in.
    - Under that deck's band the road's line now goes on no higher than the deck's top, tilted and lifted as the road is. The ground is level with the deck through the joint and falls with it.
    - It is the deck's top and not 0.1 m under it, as the ground further in is: the road drives on the terrain up to the joint. Held 0.1 m under, the ground stepped 0.14 m down at the joint of every deck: 15 sites worse.
    - It is the deck the road goes on into (one of its ends within 2.5 m of the road's end), not any deck over the point. By the lowest deck over the point, a ramp's road at Boston's Bowker Overpass went 0.14 m down before its own deck, to a wide deck beside it; at Prague a road went 0.6 m down to the deck forking from its own.
    - A road's end line is the road's own, within 1 cm: a point on it is the road's or past its end by the round-off of its coordinates.
    - Measured: 489.1 against 534.3, 12 sites better (the Tamar Bridge 6.5 from 23.9: its approaches' ends stood 0.78 m over its decks). One part worse: at Paris's Voie AX a trunk's outer wheel track steps 0.13 m (0.07 before), where it overlaps the band of a deck 0.8 m lower and the round end of the road off that deck, 9.6 m wide, now lies at the deck's top under it.
    - Not covered (#236): a carriageway on the ground beside its own line where it overlaps a deck's slab at another height (both are the solve's; the ground keeps the road's), and the deck the build makes over a tube, which the solve did not lay.
  - The decks are kept with each cell's plans (`_Planner._deck_unders`, `plancache`), so the terrain reads them without solving again.
  - Not covered: a railway's deck (its pieces are "track", as its bed on the ground is).
- **Under a track the ground is its solved bed** (#207; the user: "there's one solution to the roads/rails that is driveable, and terrain should conform to that"). The ground's plan of a track on the ground (`railways.grade_plans`) is the bed the solve gave it, the one the mesh draws.
  - **One height, one scale.** The solve's heights are elevations, as the lidar's and every plan's are. The ground's plans take a solved height as it is. Only what is drawn in a frame takes it to that frame's heights, where it draws (`railways._read_back`, `frame_up`).
    - A planning frame is a plane touching the Earth at the centre of its 25 km region; d from that centre, the Earth's surface is d² / 2R under the plane: 2 m at 5 km, 7.9 m at 10 km, 17.7 m at 15 km.
    - The track's bed was handed to the ground's plans as "up" in that plane (`grading._track_z_hook`), right for the mesh only. At Compiègne (49.4224 N 2.8068 E), 14.8 km from the centre of its region, the ground was graded to a bed 17.3 m under the track's: a trench 11 to 18 m under the track along the whole line, 6.7 to 13.8 m under the houses' ground, a pit in the roundabout's island between the two bridges, the ballast's sides drawn down it as walls. Roads and the track itself were right.
    - With the scale right the ground on the track's line is the solved bed (median difference 0.04 m), and the embankment is the lidar's again.
  - **Nothing after the solve moves it.** A step of the build (`railroadseam.couple`) moved the ground's bed toward the roads beside it, by up to 6 m, after the solve; the mesh never took the move. At Compiègne, with the scale right, it left the ground 0.3 to 1.7 m under the drawn track over 60 m stretches either side of the bridges. It is gone, with its switches. A road beside a track at another height is the solve's and the shoulders' to hold (above: "a road or a track on the ground holds the earth under it").
  - **Why no measurement showed it.** Drivability, the eval's replays and the tests plan each site in a frame centred on the site, where the two scales agree; drivability measures roads only. `tests/test_railways.py` (`SolvedBedHeightsTest`) plans a track 15 km from its frame's centre. **Open:** a site measured in its real region's frame.
- **Not realised yet: decisions the build still takes after the solve.**
  - It rebuilds decks' and tunnels' profiles: depths, abutments, leads (`roads.BridgeProfiles`, `TunnelProfiles`).
  - It chooses bridge or tunnel where a road on the ground crosses over a tube (`decks.find`: the cover left, `MOUTH_M`).
  - It still infers underpasses (`gradesep`).

## 5. How the map is read

Each rule below reads a kind of map data; none is tied to a place.

### Structures

- **A bridge or tunnel is the map's flag** (`bridge=*` / `tunnel=*`, Overture's `is_bridge` / `is_tunnel`), its range the map's (#118).
- **One exception: a bridge spans the road crossing under it** (#182, the user: "Bring back the skew only"). A deck mapped square across its road, over a road passing under it on the skew, ends inside that road's lanes on one side. The bridge range grows until it covers, across the upper road's whole width, the lower road's carriageway, a 1.5 m shoulder and a 6 m abutment slope either side, at most 30 m per end, onto the road joined at its end (`roads.SKEW_*`, `_skewed_ranges`). Bridges only: a tunnel's portals stay the map's, and a deck never reaches over a tunnel.
  - Each cell finds the reach over the roads it holds, and every copy of a road takes each deck as long as the copies in its own cell and the eight round it found it. Copies that disagree leave the plan and the drawn track ending at two deck starts: at the A61, 6 m steps between them.
  - Measured against 710.1: each cell's own reach 712.5 (Prague −21.4, the A61 +25.7 from those copies); every copy taking one deck **660.7**: Prague −39.3, the A61 −8.1, Silistra −3.9. Worse: where a deck now starts farther out, its start meets its approach in a new place (Bowker's 7927d8ea from 0.7207 to 0.6145, a 0.42 m step; Storrow +1.3, the M1 +0.8, Porte Maillot +0.4).
- **A `layer` or `level` with no bridge or tunnel tag is an order for drawing, not a structure.** The road stays on the ground (#135). Examples:
  - a tram along its street at `layer=1` (Birmingham's Bull Street);
  - car park and depot floors (Barcelona, Perth);
  - approaches in cuttings or on embankments.

  **Not in the code yet.** Today a level alone still makes a deck (above 0) or a tunnel (below 0). Reading it as drawing order solves Barcelona's depot, Perth's car park and Birmingham (1,−8), but it leaves 2–5 m ledges where the S1's tunnels at Rautenweg and Breitenleer open onto their cuttings, which are mapped `layer=-1` with no tunnel tag. It merges once those portals are smooth.
- **The levels order stacked structures of one kind:** decks by their level, tunnels by theirs (`gradeshapes._over`).

### Pieces and paths

- **Each piece of a road is cut by its ranges** (ground, deck, tunnel) and holds only the map nodes on its own stretch (#133).
- **A road's stretch along its own deck or tunnel is cut out of it; a single point by the structure is not a stretch** (`network._cut`, #199). Issy's car park entrance passes over its own exit tunnel at 24°, one point of it within reach of the tube. It was cut in two there, 2 m from the street, with nothing taken out. The second piece still held the street's node and was joined to the street again, so the street was held level between the two joins.
- **Two pieces of one road at different levels meet end to end only,** never one's end on the other's middle (#133). Examples: a loop ramp over its own start (Pregerson); a spiral (Kawazu).
- **A link's ground part is a link,** like its deck and tunnel (#133).
- **A piece at another level is never a copy of another piece,** however near it lies (#148). Copies are one piece read from two map cells: same road, kind and level. Example: Kawazu's level-2 turn lies along its level-3 turn from end to end, and was dropped as its copy.

### Crossings

**A crossing with no clearance** is one of these (`layers.py`):
- **"grade":** the two are at one level and the map has no node of both there, so it says nothing of their heights.
- **"apart":** two tunnels at one level; the map does not say which is under.
- **"merge":** ordered by levels alone, within 20 m of a path's end. This is a ramp merging, mapped as crossing.
  - **A road does not pass under or over the carriageway it merges into** (`samples.volumes`, `_merging`, #199). To join a road, a ramp's line runs into that road's width, at a shallow angle for tens of metres. Where the map has it a tunnel or a deck up to their node, the volumes asked it clear under or over the very road it meets there. On the stretch of two roads' overlap that runs into their join, a pair holds its clearance only where the structure's own road climbs it from the join at its grade. The road on the ground it joins is not bent to make the room.
    - Why not "joined" alone: that counts both roads' climb, the street's own grade too. Issy's car park exit, a tunnel up to its node on Rue Aristide Briand, was held 5.15 m under the street 20 m from the node (17 % for the ramp, 14 % for the street). That was 0.33 m more than the two can part with the street's curve law, and the block had no answer. With the first fault below fixed it had one: the street rose 1.05 m and fell 1.18 m on flat ground, at up to 8.3 %.
    - Yokohama's link deck beside the motorway it joins 28 m on (10 % for the link) was held 6.35 m over it: no answer either.
    - A tube running a long way under the street it surfaces into stays under it: only the last stretch, as long as its own grade needs for the clearance, is the merge.
    - Measured: both blocks solve, Rue Aristide Briand lies on its ground, and drivability is unchanged on all 31 sites (630.7).
- **"open":** within 20 m of where a road ends that the map joins to nothing driven (no road, only a footpath or nothing; for a track, no track) (#135, the user). The road goes on off the map there, and the map says nothing of its height. Example: La Défense's car park spiral rises from a node only a footway touches, its car park not mapped, and 2 m on the map has it over the Tour Légende's delivery tunnel.
  - An end outside the area the block read may go on to what was not read, so it is not one.
- **"joined":** no route between the two places, through the map's joins, can part them by the clearance (#135). Examples: a raceway's deck crossing its own ground approach 14 m from where they meet (Vienna's Südtiroler Platz); a service tunnel at La Défense passing 5.25 m under a junction 9 m from the node it starts at. Along a route, a stretch climbs at most its length × the steepest grade of the members it runs along, not of one only touching its end (#155: Bologna's trench, read at its side street's 11 % and not its own 9 %, seemed partable by 5.55 m 24 m from their node where the laws allow 5.02, and the 5.15 m clearance there had no answer). Across a join it climbs nothing.
  - The map then says both "they meet" and "one passes over the other". Its joins (topology, which every router reads) outrank its layer (drawing order).
  - The search is bounded by the clearance divided by the grade: about 40–160 m for roads and about 250 m for track. It never leaves the block.

## 6. Runtime limits

- **A height depends only on map data in a fixed window.** Blocks are on a grid fixed in the planning frame:
  - a 1.5 km core;
  - heights blended with the neighbouring block over 100 m;
  - 300 m of margin, and 300 m more read.

  A block is solved once and comes out the same whichever cell asks.
- **A road under the car never moves.** Nothing beyond the block's window, and nothing about where the car is or what is loaded, may change a height (the user, 2026-11-28).
- **A block is solved before the car can see it**, within the distance the game preloads. Today the look-ahead fetches the map data only, up to 4 km; the 3D blocks are solved when the tiles are asked for. **Open:** solve the blocks ahead too.
- **A block solves in seconds**, and a contradiction is named quickly. Pregerson's unsolved block took 6193 s of the eval's 3-hour budget. **Open.**

## 7. Open questions for the user

1. **A link's vertical curve.** A motorway link is driven at its motorway's 130 km/h, a 665 m curve. Is that the law for links, or do links get their own driving speed? (Pregerson, #133.) Links at their own law or at 80 km/h do not alone solve Pregerson's block (#135).
2. **`tunnel=building_passage`.** It is a road through a building at street level, which Overture gives as a plain tunnel. Read the OSM value per way through the tag join, so a passage is ground? Bowker's block now solves without it.
3. **Solving the blocks ahead** of the car within the preload distance (section 6).
4. **Who chooses bridge or tunnel** where a road on the ground crosses over a tube. Today `decks.find` does, after the solve, by the cover left and the mouth's distance. By the invariant (section 1) it is the solve's choice. Does the map say it (a ground road over a tunnel is the tunnel's lid), or does the solve choose by its own heights?
5. **A branch's grade where it leaves its road.** A path through a fork keeps its curve, but a branch leaving it is tied only by height, so its grade can jump there. Should a branch leave on its road's grade, as a ramp's taper does? Answered in part (#230, section 4): while its lanes overlap its road's, a branch is on that road's pavement. Its grade along its own line is still free past that.
6. **Roads crossing at one level with no node** ("grade"). The map says nothing of their heights there, and the solve leaves them free (section 3). The build blends their surfaces where their carriageways overlap (section 4). A road the map crosses over another's ground part, where the bridge range stops short, is 9 m under it in the solve (the A20): is the map's bridge read too short there?
