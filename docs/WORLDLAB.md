# worldlab: see and measure what the mod loads, without BeamNG

`tools/worldlab` records what the real world server sends for a place, then answers questions about the recording:
what it looks like, what is wrong with it, when each part came, what it weighs, what a code change changed. No game,
GPU or window is needed, so it works in a terminal, in CI and for AI agents. It uses the server's own Python packages
(`server/requirements.txt`) and nothing else.

```sh
.venv/bin/python tools/worldlab capture 39.2834 -76.5934 --out build/lab/a    # minutes on a first visit
.venv/bin/python tools/worldlab check   build/lab/a                           # what looks wrong, and where
.venv/bin/python tools/worldlab drive   build/lab/a                           # a car and a truck down every road
.venv/bin/python tools/worldlab report  build/lab/a                           # how it loaded
.venv/bin/python tools/worldlab render  build/lab/a --camera orbit:400,200,35 # a PNG
.venv/bin/python tools/worldlab view    build/lab/a                           # walk round it in a browser
```

`build/` is git-ignored. A capture holds coordinates and map data: do not commit one, or attach a player's.

## Testing repeat visits

Use `--repeat-profile` on **every** visit in a series, including the first. Use the same `--cache` and separate
output folders. The server includes its user directory in terrain block keys. The usual random directory can
make a return visit rebuild those blocks even when the road and texture caches hit.

```sh
for visit in 1 2; do
  .venv/bin/python tools/worldlab capture 38.85 -98.2 --small --steady --setting viewDistanceKm=3 \
    --cache build/lab/ks-cache --repeat-profile --out build/lab/ks-$visit \
    --drive-at 30 --drive 55 --speed 32 --heading 0
done
```

WorldLab creates an empty private directory in the system temporary folder at a path derived from the cache
location. It removes the directory after each capture. This models a restart with the same profile path and
the server cache intact. Game files, preferences and player data never carry over. Run one capture per cache
at a time. If that path already exists, WorldLab refuses to open or clean it. A pack capture has a disposable
cache and cannot use this option. Check `repeat_profile` in `meta.json` and compare runs with the same mode.

## Finding a bug with it

1. `capture` the place. It ends when the server's own progress says everything has come and no file came for 20 s, or at
   `--timeout`. The progress does not count far buildings: one or two may still be on their way.
2. `check` lists findings, the worst first. Each names a place and a ready `--camera`.
3. `render --camera <that>` to look. Add `--require-visible` for comparisons so a camera with no visible geometry fails the command. Without it, the renderer warns on stderr and saves the empty image. `--mode kind` tells road from sidewalk from terrain; `--wire` shows triangles.
4. `pick X Y` with the same camera and `--size` says what a pixel is: object id, material, triangle, height, latitude
   and longitude, when it came, and the number of its message in `messages.jsonl` (counted from 0).
5. Change the code, `capture` again to another folder, `compare` the two. `--server-dir` runs another checkout's server;
   `--env NAME=VALUE` tries a server setting. `compare` says where floor, road or headroom was lost, gained or moved; for a
   change of the roads add `--drive`. [`pr`](#checking-a-pull-request) does all of it for a branch, from a map data pack.

For drive captures with server counters, `report --json` includes process CPU seconds alongside the drive's writes
when both endpoints were sampled. `missing_elevation` lists XYZ tiles from missing DEM errors in the server log.
With `BNGE_CIP_ELEVATION=1` this also includes offline Mapterhorn requests even when a parent tile succeeds. Each DEM instance logs up to 4,096 distinct input gaps. Counts include repeated mentions. Use the IDs to check offline coverage before interpreting missing roads or steps.
For aligned active blocks, `compare` matches ground materials by name so a reordered palette is harmless.
Holes and out-of-range IDs are excluded from the material count. Check for incomplete loads and late photo or pad
revisions before attributing a difference to a cache change.

**The world is a new player's.** The server gets the settings a player has who changed none: `start.py`'s own code puts
the switches that are on by default into its environment and picks the map data's release, and the view distance (to the
horizon), terrain and building detail, signs and road wear are read from `settings.lua`. The teleport's origin is on the
mod's grid. `meta.json` and `report` name the settings, switches and map release in force, and `compare` says when two
captures were not made alike.

To look at another world:

- `--setting NAME=VALUE` changes a setting by its name in `settings.lua`. `quality=low` (or `medium`, `high`, `ultra`,
  `extreme`) sets that preset's knobs. A setting that only the game reads, or whose own switch is off, is refused: it
  would change nothing here.
- `--revamped-roads` turns the Revamped roads switch on.
- `--quick` makes a smaller world (8 km of far field) that settles sooner. `--small` also sets the
  server's Max RAM to 4 GB, as for a small machine: fewer workers, smaller caches and coarser far tiles (where the server
  takes less by itself, under about 13 GB of RAM, that stays). It can pass that for a moment. Compare it only with another `--small`.
- `--steady` is for captures of different days. The season, snow and wet roads go by the date and the live weather, so a
  fixed season alone does not hold them still: it sets `seasonDate=10-15` and turns `expWinter` (with the leaf cycle,
  local snow and local road state) and `expWetRoads` off. The map release can still change: to hold it too, give both
  captures `--env BNGE_OVERTURE_RELEASE=...` with the one `report` names.

`check` before reading a picture: a blocked or failing download makes a world with parts missing, and `data-sources`
says so. That is not a bug in the generator.

## Commands

All but `view` take `--json`. `COMMAND --help` lists every option.

| Command | What it does |
|---|---|
| `capture LAT LON --out DIR` | Starts `earthd.py` as a new player's launcher does, plays the mod's side (hello, teleport, commits, poses, terrain follow, rebases) and records. `--drive S --heading --speed` then drives straight. `--settle-after-drive S` allows up to S seconds after driving for the remaining tiles to arrive (default 120, still subject to `--timeout`). `--stop-after` and `--drive-at` do not wait for the world to settle. `--rebuild` builds road tiles again, `--offline` downloads nothing. |
| `render DIR` | Pictures: `--camera` (repeatable) `drive`, `chase`, `orbit`, `top`, `eye`; `--mode` `look kind object level load material height normal`. `--collision` draws the collision shapes, `--wet` the puddles (the game shows them on wet roads only). |
| `pick DIR X Y` | What that pixel shows. |
| `check DIR` | Findings; exit status 1 when one is an error. `--only roads,items`. |
| `drive DIR` | Drives a car and a truck down every lane of the AI's roads; exit status 1 when an error was found or nothing could be judged. `--vehicle car`, `--near LAT,LON,M`. See below. |
| `rails DIR` | Pushes a wheelset round every railway switch and level crossing of a capture made with `--setting expRailCollide=true`, over what is solid for a train on that route: a rail missing under a wheel, something in the flanges' or a truck's way (a crossing's gate or a tree too), a turn too sharp or rails that jump sideways, a step under one wheel or both, rails at two heights or not a gauge apart. It looks every 0.1 m. Only where the road tiles have come (it says how much was left out). Exit status 1 when there is a fault or nothing was judged. A station of 80 routes takes some minutes. `--near LAT,LON,M`; `--lines OTHER` takes the routes from another capture of the place. |
| `report DIR` | When each kind of tile came and how far round the car it was complete, tiles sent again (and how many of those were unchanged), triangles / materials / MB on screen, the server's CPU, memory, jobs, waits and downloads. |
| `compare A B` | Objects only in one, moved, or changed in shape, materials, texture coordinates, colours or photo; placed items; the terrain's changed samples and holes; load times; settings that differ; where floor, drawn road or headroom was lost, gained or moved ([below](#floor-road-and-headroom-before-and-after-a-change)). `--drive` also drives both and says which road faults are new, worse, better or fixed; exit status 1 when one that is new or worse is an error, or nothing could be judged. See [below](#road-faults-before-and-after-a-change). |
| `pack LAT LON --out FILE` | Keeps the downloads one place is built from in one zip file, and proves it: see [Map data packs](#map-data-packs-captures-without-a-network). |
| `capture --pack FILE --out DIR` | The world of a pack, from its files alone and with no network. Exit status 1 when anything was missing. |
| `pr --pack FILE --out DIR` | The world before and after a change of the code, and whether its roads got worse: see [Checking a pull request](#checking-a-pull-request). Exit status 0 pass, 1 new or worse error, 2 could not judge. |
| `view DIR` | Serves the recording to the browser viewer's page ([VIEWER.md](VIEWER.md)) on 127.0.0.1. No earthd and no Rust build. |

`--at-time S` (render, pick, check, drive, view) shows the world S seconds after the teleport. A few of them in a row show how
it loads; `--mode load` shows the same in one picture, each object coloured by when it came.

## What the checks look for

| Check | Finds |
|---|---|
| `session` | A failed or unfinished run, server errors, a generation swap that never ended |
| `pack` | Only for a capture from a pack: anything the server wanted that the pack does not hold, any request that went out, road plans or road tiles made short of data |
| `data-sources` | Download hosts that failed, road plans made short of data |
| `missing-files` | Messages that named a file which was not there |
| `left-out` | What was sent for the game to show and this tool does not draw (wind turbines, for one), and parts of a road tile it does not know |
| `shapes` | Shapes that do not decode, invalid vertices or indices, ground tiles without a photo |
| `ground` | Holes, two ground tiles over each other, steps at the terrain block's edge, ground cut away for a tunnel or an underpass with nothing in it |
| `roads` | Road and sidewalk surfaces under the ground, or in the air with no deck |
| `items` | Trees and street furniture off the ground, trees inside buildings; it names the groups whose height it did not check |
| `near-detail` | No road tiles at all, or some missing round the car, though the world says it has loaded |
| `resends` | Tiles sent again with nothing new in them |
| `log` | Errors and the commonest warnings of `server.log`; work called off by a teleport or the end is listed apart |

A finding is a place to look at, not a verdict. The limits are constants at the top of `tools/worldlab/checks.py`. No
findings does not mean no bugs: nothing here checks lane markings, building shapes or signs.

## Driving it

`drive` sends a car (1.85 m wide, 1.5 m high) and a rigid truck (2.55 m, 4.1 m) down every lane of the AI road graph the
server sent, and through the tunnels the AI leaves out, inside the terrain block. They meet only what the mod makes solid (`roads.lua`): the physics ground with
its holes, and the road tiles' collision shapes. So a deck that is drawn but has no collision is a hole here, as it
would be in the game.

| Finding | Means |
|---|---|
| `hole`, `drop` | Nothing solid under a wheel, or under the road as it is drawn; or the ground suddenly lower, or a deck that begins high over it |
| `blocked`, `low` | Something solid in the lane, or too little height |
| `item` | A tree, post or barrier placed in the lane |
| `step`, `scrape` | A ledge or sharp kink under a wheel; the underbody or nose hits something |
| `grade`, `lean` | Too steep along the road, or across it |
| `crest` | At the AI's own speed the road falls away faster than the car does |
| `graph` | The AI's road is not at the height of the ground or deck |

`hole`, `drop` and `blocked` are errors on a street or bigger road, and warnings on service roads, lanes and
tracks (`drivability` under 0.7), which the map often draws through a building. What is found within 15 m is one place,
under its gravest kind, an error before a warning; `also` names the rest. A bridge and the road under it are two places.
`camera` looks at it from the lane, as a driver would. For `blocked`, `from_m` to `height_m` is how high over the wheels things stand or hang in the lane: under a
deck or a roof, `from_m` is the headroom (0.35: that or less; a `height_m` near 2.5: that or more). A fall of 3 m or more
ends there: the lane goes on where there is road at its own height again; so it does after a ledge or a wall the wheels
came onto. `on` is the object, for `render` and `pick`. `--json` lists every place, the
text the first four of each kind.

It does not know tyres, springs, steering or turning room. Each road is followed straight on through a junction, turns
are not driven. Each lane is driven one way: a ledge or a drop is found from either side. A tunnel has the lanes and width of
the road that leads into it, and one middle lane if none does. Its height is that of its built floor, told from its roof,
the hill and other tunnels that cross it; the graph's height at a tunnel's mouth, which can be the hill's, is put right from
it (and still told as `graph`). The summary says for how much of it no floor was found, only the hill it goes through or
nothing (a tunnel under water may not be built at all): there only the beginning and the end are judged, or all of it where
the ground runs level onto the tunnel's floor. Roads outside the terrain block or without their tile yet are counted as
not judged, and so is the gap before such a tile where a bridge's deck is missing: the deck can be that tile's. The limits
are at the top of `tools/worldlab/drive.py`.

### Road faults before and after a change

`compare A B --drive` drives both captures and looks for each fault of the one in the other. Two findings are the same fault
only when they are on the same lane, for the same vehicle, at the same height of the road, within 8 m along it, of the same
kind and about as large. So a bank that is new beside an old kerb is told, though `drive` shows both as one place.

| State | Meaning |
|---|---|
| `new` | b has it and a drove there without it, or a had no road for that vehicle there (`why` says so). |
| `worse`, `better` | In both, but larger or smaller by more than 10 % and a least amount for each kind (0.25 m for a drop). For `low`, lower is worse. A floor that is missing for over 2 m where the other has one is worse too, however deep the fall. |
| `fixed` | a has it and b drove there without it. |
| `only_b`, `only_a` | The other did not drive there: its tile had not loaded, it is outside the block, the tunnel was not built, or there was no floor (`why`). Nobody knows whether it is new or fixed; capture until it has settled. It does not change the exit status. |
| `same` | Only counted; `--json` lists them. |

`drop_m_a` and `drop_m_b` are the size in each, `missing_m_a` and `missing_m_b` how far the floor is missing, `a_has` what else
a had on that lane there, `also` what else belongs to the same place. Something else in the way (a wall where there was a
deck's edge) is new unless it is as high. `--vehicle` and `--near` are as for `drive`.

It takes as long as two `drive` runs if the two have the same AI road graph. If they have not, both are driven both ways, since
which way `drive` goes down a road hangs on the graph (a drop from the one side is a ledge from the other). That takes twice as
long, two or three minutes for a big city, so give `--near`. It can also tell a fault that `drive` alone does not, as it goes one way.

Limits:
- A new fault of the same kind on the same lane within 8 to 12 m of one about as large, or larger, is not told.
- A road moved sideways by over 2 m or up by over 3 m has all its faults as new, and as fixed or `only_a`.
- A few centimetres can make one kind of fault another: a 0.33 m kerb is a `scrape`, one of 0.36 m is `blocked`, and so new.
  `a_has` shows what it was. A road whose nodes moved a little can do that too, as it is looked at every 0.25 m.
- A fault that only became an error because its road is now a major one is the same.

## Floor, road and headroom before and after a change

`compare A B` also looks straight down on both worlds, in squares of 0.5 m, wherever a solid shape, the drawn road or the
terrain block is not the same, and pairs what it finds there by height. So a deck and the street under it are two floors,
and a shape that is only cut up or named in another way is no difference. It says how many m² of each change there are, how
much of it is on a road, and for each place where it is, a camera and the sizes.

| Change | Means |
|---|---|
| floor lost, gained | Something solid to drive or stand on is in one and not in the other within 3 m up or down. Ground is lost only where there is a hole. `above_next_m` is how far under it the next solid thing is in the other capture, `nothing_below_m2` for how much of it there is none, `under_ground_m2` for how much of it the ground is now over it (a bridge that became a bank). |
| floor lowered, raised | By 0.05 m or more; the ground by any height. `most_m` is the most, and there the place's position is; `mean_m` the mean, `most_on_road_m` the most on the road if that is another. |
| headroom lost, gained | The room over a floor changed by 0.1 m or more. Room over 5 m counts as 5. `room_m_a`, `room_m_b` are those of the lowest spot, `on_road_m` those of the lowest on the road if that is another; `under` is what hangs or stands over that lowest spot. Room 0: a building, a railway's track (`rail`, `railcol`) or a wall stands on it. |
| drawn road lost, gained | The road as it is drawn. Whether there is a floor under it is told apart. |
| drawn road lowered, raised | Against its floor: the sizes are by how much more it moved than the floor under it. Where one capture has no floor under it, by how much it moved. |

A floor is the terrain, a deck, a tunnel, a sidewalk: what `drive` takes for solid and what looks up, has 1 m of room (0.2 m
where it carries the drawn road), and is no building, rail or barrier. "On a road" is where the drawn road lies on it.
The text shows four places of each change, those with the most road first; `--json` has all, under `surfaces`.

`camera` is for both captures (`render A --camera ...`, `render B --camera ...`): beside the place where that has a clear view,
else from the air. Where the two need other ones, `camera` is for B and `camera_a` for A. `camera_of` is there when the
place's own position is hidden in one of them and the camera shows another part of it. `no_clear_view` names the captures in
which something solid is before it. With `ab` none was found, and `camera` is only a look from straight above: `pick` at its
middle names what is over the place, and `--hide` with that kind takes it away, but also the place itself where that is of the
same kind, such as a deck under a deck. Trees do not count.
`--near LAT,LON[,M]` looks only there.

These are differences, not faults, and do not change the exit status: a new bridge is a floor gained. Whether one can drive on
it is what `--drive` tells.

Limits:
- Only the terrain block without its outer 4 m is looked at, and only where both captures have it. Road triangles that differ
  outside it are counted in a note.
- What a road tile brings that has not come yet in a capture that had not finished loading is not judged, and is counted.
- Strips under 1 m wide are only counted, unless they are floor or headroom lost on a road; so are spots under 0.5 m². A slot
  narrower than 0.5 m can fall between two squares: `--drive` finds those where a wheel goes.
- An upright wall has no area seen from above. A new one on a road is told where its top is wide enough.
- Which floor of the one world is which of the other goes by height and by which carries the road. A road moved by more than
  3 m is a floor lost and one gained.
- Trees, street furniture, placed guard rails and jersey barriers, and snowbanks are not looked at (`drive` tells all but the
  snowbanks as `item`).
- A part of a building that has no underside, such as the edge beam of a parking garage, counts as standing on the floor.

It takes some seconds, and up to a minute where nearly everything in a big city differs.

## Map data packs: captures without a network

```sh
.venv/bin/python tools/worldlab pack 38.85 -98.2 --out build/lab/kansas.zip            # needs the network; minutes
.venv/bin/python tools/worldlab capture --pack build/lab/kansas.zip --out build/lab/k  # needs none
```

The same place, from the same map data, on any machine and any day: for a test that must not depend on a download host,
or to `compare` two versions of the code with nothing else changed.

`pack` captures the place online into an empty cache, again with only the raw downloads kept, until nothing new comes.
Then it makes two captures from the pack without a network. It writes the pack only when both had all they asked for and
both worlds are the same as the online one, compared by what is on screen and by the last message of every kind and tile
with its files (the ground's photo and paint, water, bridges, the AI's road graph). Otherwise it says what was wrong.
`--radius KM` is the view distance (8; at most 30), `--keep DIR` keeps the captures.

**What is in one.** The files as they were downloaded, `manifest.json` (place, map release and build, server commit; each
file's source, size and SHA-256; each source's licence and credit), `ATTRIBUTION.txt`, and in `licences/` the texts of
Apache-2.0 and CDLA-Permissive-2.0 where a data set is under them, with Foursquare's notice (all from `docs/licenses/`). Results of the server's code (plans, tiles, decoded heights) are left out, because a capture is there to test that code. `RULES` in
`tools/worldlab/pack.py` lists every kind of file that may go in, `LICENCES` and `CLEARED` the licences a map cell's data
may have. Anything else stops the command after the first capture: a new source needs its licence checked first. Some
places read data that may not be passed on, and cannot be packed.

**A pack's captures are made with fixed settings**: `--steady`, no 3dmr.eu models, no weather, and none of the finished plans
and lidar answers the project hosts. `--setting`, `--env` and `--extra` still work. One that needs more data than the pack
holds makes the capture fail, and says so.

The server does not wait for the land cover and the tree heights to be decoded: a road plan or a photo made before that goes
by a default, and which ones are is a race. So `capture --pack` decodes them before it starts the server. A capture
without a pack still has the race, as a player has it.

**When the code changes what it reads**, or the project publishes cells made by other code, an old pack stops working and
the `pack` check says what was wanted. Make it again.

**A pack from someone else** is checked before the server sees it: its paths against `RULES`, its files against their
sizes, limits and hashes. That shows that it is whole, not who made it or that its credits are right: compare the SHA-256
of the file with the one its maker gave. The map's own packed formats have no limit on what they unpack to, so a pack made
to do harm could still fill the memory, or keep the server busy until `--timeout`.

Do not commit a pack. Its size is about 150 MB for 8 km. Where packs are published is the maintainer's decision, and
whoever publishes one passes on the map data. The credits and licence texts are in it. `pack` says what is left to do
before that: Mapterhorn has to be asked about its elevation tiles of zoom 13 and up, which come from many sources with
their own terms. Only zooms 0 to 12 are cleared (`CREDITS.md`).

## Checking a pull request

```sh
.venv/bin/python tools/worldlab pr --pack build/lab/kansas.zip --out build/lab/pr            # this branch against dev
.venv/bin/python tools/worldlab pr --pack A.zip --pack B.zip --base dev --head . --out build/lab/pr
```

It checks out both sides into folders of their own under `--out` (your checkout is not touched, and they are removed at the
end), builds the place of each [pack](#map-data-packs-captures-without-a-network) from both, and compares the two captures with
`drive`, `check` and `compare`. `--head .` is the checkout as it is, with what is not committed (a note names the files git does
not know yet). The base is the commit where the change left `--base` (the local branch or a remote's, whichever the change has more of; a note names another remote's), so later work
of others on `dev` is not counted. Nothing is fetched: `git fetch` first.

| Exit status | |
|---|---|
| 0, pass | Both worlds were built whole and driven, and the head has no new or worse error. Old faults and warnings do not count. |
| 1, new fault | A new or worse road error, an error of `check` about something the base has no such error about, a tunnel that is not built any more, or over 20 m of lanes that lost their floor. |
| 2, could not judge | Never a pass. Something was missing from the pack, a world did not settle, over 20 m of lanes the base drove have no road the head can drive near by (taken out on purpose, or lost?), over 20 m of lanes whose drawn road surface is gone or under the ground, or whose markings are where the ground is the road's surface, or whose paved ground is not paved any more, an error is at a spot the base could not drive, or the change is one this cannot see. |

A run that was stopped (Ctrl+C) ends with 130: nothing was judged.

With several packs, one new fault decides; otherwise one that could not be judged does.

`--out` then holds `report.json` (both commits, and for each place the verdict and why, every fault, the surfaces and the
pictures with their cameras) and `places/PACK/`: the captures `base` and `head`, for `view`, `render` and `pick`, and `pictures`.
Each picture shows base and head from the same point: from above, from the road next to the car both ways, at each new fault and
where a road lost floor or headroom, inside tunnel mouths and under bridges. Those of faults, lost surfaces and tunnels have a
second row with only what is solid, because a drawn road hides that the floor under it is gone. Up to 8 of a kind are drawn, the
nearest to the car first: of the faults errors before warnings, of lost surfaces the 6 largest, floor, headroom and drawn road in
turn. The report counts those left out.
`--no-pictures` skips them. In the lists, `a` is the base and `b` the head.

**A pass is about the packs' places only.** When both worlds are the same the report says so: the change did nothing there, so
take a place where it does something.

Run it again with the same `--out` after the next commit: a capture is used again when the pack, the tool, the installed Python
packages, the kernel and every file of the commit that gets into a capture are the same, and the server's switches in the environment (`BNE_*`, `BNGE_*` and the like). Two runs at once need two folders.

What it cannot judge:
- **The game's side.** Changed Lua and UI files are named in a note, and a change of nothing else is exit status 2.
- **The server's Rust kernel**, unless you pass `--build`: the module in the repository is not rebuilt in a pull request, so
  without it both sides would run the old one. `--build` compiles both sides (minutes the first time, kept in
  `~/.cache/beamng-earth-worldlab-kernels`) and needs Rust. With rustup, a `rust-toolchain.toml` in one of the two commits picks the
  compiler, which rustup may download.
- **Other versions of the Python packages.** Both sides run with those installed here, so a change of `server/requirements.txt` is
  never a pass. To see what they do, `capture` a pack, install them, `capture` it again into another folder and `compare` the two.
- **A change that reads other map data** than the pack holds. Make a pack with that code.
- **A road that lost one of its lanes**, or one of two roads within 8 m of each other. The kilometres driven, which it prints for
  both sides, show that; the verdict does not.
- **Drawn road or paving where no wheel goes.** It looks under the middle of each lane and under the wheels of a car and a truck
  there. What a road lost beside that passes. A note gives the area if over 1 % of the paved ground went, and the list of surfaces
  has a drawn road that moved by over 5 cm.
- **Drawn road or paving lost in short pieces where the lanes moved too**, by more than 0.7 m: it then looks for them within 8 m, not
  wheel by wheel. Under 20 m in all pass as well. Of markings on paved ground, some within 30 m are enough.
- **What a drawn road looks like.** Another material, or no paint on a road that has a drawn surface, passes. The report has a note
  with the area of each road material that changed by more than a tenth and 50 m2.
- **What one does not drive on.** Roads and bridges beyond the terrain block, buildings, trees, signs, water and the ground's
  photos are no part of the verdict, unless `check` finds an error in them or they stand in a lane: a world that lost all its
  buildings passes. A note names the kinds of message the head's server does not send any more. Look at the pictures.
- Whether a surface that moved is meant: the report lists it, the verdict does not count it.

An error of the log that the base has too is no new one, however often it comes; a note tells when it comes ten times as often.

It runs the code of both sides on your computer, with your rights. Read a stranger's change before you run it. Environment
variables that look like a key or a login, mostly by their names, are not handed to that code, but it can read your files.

No automatic test runs a server on two commits: the tests of `worldlab pr` put recorded worlds in the captures' place.

## What it shows, and what it cannot

It replays the mod's own rules where they decide what is on screen: far tiles wait for their swap, a generation swap
appears at once, a building shows at one level of detail, tiles are placed rigidly at their pivots, and far tiles
under the terrain block are hidden or sunk (`scene.py` names the Lua each rule comes from). If you change one of
those rules in the Lua, change it there too; a test compares the road tiles' part names with `roads.lua`.

It cannot tell you:

- **How the game performs.** No frame times, no engine loading or collision times. The report's times are the server's
  and the wire's. For frames use the runtime profiler ([RUNTIME_PROFILER.md](RUNTIME_PROFILER.md)). One capture's
  time is not a benchmark: repeat it, on a machine doing nothing else, for a performance claim.
- **How it looks in the game.** No shadows, weather, material textures or reflections. Trees and street furniture are
  stand-ins, because their shapes are the game's and not in a recording. Outside the terrain block a road's asphalt is
  in the ground photo, so where no photo came only its markings are drawn.
- **What the mod's Lua does with a message.** The mod does not run here (`mod/tests/` covers it).

"Checked with worldlab" is not "checked in a game".

## A capture's files

`meta.json` (place, options, settings and switches in force, server commit, how it ended), `messages.jsonl` (every
message both ways, with its time and the content name of every file it named), `blobs/` (those files as they were when
the message came, because the pooled shape files are rewritten later), `usage.jsonl` (the CPU and memory of the server
and its workers each second, Linux only; `pss_mb` counts shared memory once), `jobtrace/` (`tools/jobtrace_report.py` reads it too), `server.log`.

`capture` never uses the player's cache (`~/.cache/beamng-earth`): it has its own, `~/.cache/beamng-earth-worldlab`,
which grows with each new place and can be deleted. `--extra` may not name another. It writes only to a new or empty
folder, or over an earlier capture with `--force`.

### Comparing drive costs

Run `python tools/worldlab compare A B` with two capture directories. Alongside the terrain and object differences, check the capture length, distinct tile counts, gross server writes, writes during motion and CPU seconds during motion. The comparison warns about different drive headings, speeds or durations. Check that both captures settled and covered the same area before interpreting a lower total as a saving.

With `--json`, the two entries of `performance` correspond to A and B in order. Each includes the available drive, tile, motion, write and road plan measurements. `motion.cpu_s` uses the nearest CPU readings independently of Linux write counters. Its sample times can differ from `writes.drive` when I/O counters were intermittent. The comparison shows `n/a` for a missing measurement opposite a recorded value, including zero. `plans.builder_cpu_s` sums thread CPU for completed plan events where the process owned the work. These events can overlap other job timers and exclude work still running at cutoff.

### Measuring writes on Linux

When `/proc/PID/io` is readable, `usage.jsonl` also includes `write_bytes`, `cancelled_write_bytes`, `syscw` and
`wchar`. The first two are the kernel's accounting of writes charged and writes cancelled. `syscw` counts write
calls and `wchar` counts bytes passed to them, including pipes, sockets and logs. These cover the whole server
process tree, including generated game files outside the cache. They cannot measure physical SSD wear.

`report` shows the last sampled counters. For a moving capture, `meta.json` records `drive.started_s` when
motion begins. `report --json` gives the approximate driving interval in `server.writes.drive`, using the samples
nearest the start and end of motion. The subsequent wait for the last tiles is excluded. Samples are about a
second apart. If a boundary is missing or a counter goes backwards across those two samples, the interval is
omitted. Older captures remain readable.

Tests: `.venv/bin/python tools/run_tests.py test_worldlab`.
