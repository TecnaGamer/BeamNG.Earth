# Native world server: goal, plan and audits

Working notes for moving the world server to Rust and removing Python. Written with Claude Code on 2026-12-27 against `dev` at `c329067d`. **This is a proposal. No maintainer has reviewed or accepted it.**

| File | Content |
|---|---|
| [GOAL.md](GOAL.md) | what "done" means, and the baseline numbers |
| [PLAN.md](PLAN.md) | the route, the first step, the decisions needed, the risks |
| [PLAN_CHECK.md](PLAN_CHECK.md) | what an independent check confirmed and corrected |
| [AUDIT_PRS.md](AUDIT_PRS.md) | state of the 246 open `rust/*` PRs |
| [AUDIT_COVERAGE.md](AUDIT_COVERAGE.md) | what the native server of #2120 can and cannot do |
| [AUDIT_RUN.md](AUDIT_RUN.md) | the native server built, run and compared with the Python server on Linux |

`PLAN-1.md` (an earlier plan), the `hostrun_*.py` scripts and the raw logs named in the texts are not in this folder.

## Progress

As of 2026-12-31, 02:50 UTC. `dev` is at `4532e397` with native 743. No release contains the native server.

- **In `dev`:** #2120, #2224, #2227, #2379, #2396, #2397, #2423 and #2439. #2396 brought in #2229, #2231, #2234, #2237, #2253, #2267, #2270 and #2271, which are closed.
- **Drafts:**
  - #2300, #2302 and #2315 build on each other: waiting blocks, messages about progress, quick ground. Still on native 738, where GitHub's checks were green. They follow after the tunnel work, one at a time.
- **In `dev`: #2453,** the first three of ten pieces of the shared road rules: road widths, the US gravel rule, lane counts with ramp widths. It came in with #2440 (native 743) on 2026-12-31 and is closed.
- **In `dev`: #2477,** the fourth piece, whether a road is in town. Also came in with #2440 and is closed.
- **Draft #2483,** on top of #2440: the fifth piece (Sweden, roundabouts, short links, sidewalks, pass and winding roads, the specs of bridges and tunnels) and a test that compares the native width table with `roads.py`.
- **Draft #2488,** on top of #2483: the sixth piece, which roads are the two sides of a divided road. Same results as before; the road rules of the slowest real cell measured (Manhattan) take 1.7 ms, before it was 9.0 ms.
- **Draft #2484,** on top of #2440: a renewal of the elevation archives' list that could come 10 minutes late, and a test that could hang.
- **Draft #2498,** on top of #2488, also contains #2484: the seventh piece, how the words of the map are read and where the rules for Sweden, Japan and European streets apply, same results as before; and a follow-up to #2484 for three rarer cases of the late renewal.
- **Draft #2503,** on top of #2498: the eighth piece, bridges and tunnels, and the last switch of the ninth, how smoothly big roads follow the land. No difference from the Python server's rules in 71,884 real and 184,986 random roads. Native road strips still differ at some short tunnels, because two open pull requests (#2389, #2398) change that rule.
- **Draft #2506,** on top of #2503: with a developer option the server finds the project's published map cells and downloads those around each new block into the cache, byte for byte as the Python server at six test places. Reviewed.
- **Draft #2520,** on top of #2506: the finished blocks of the Python worker use those map cells. The worker asks the Rust server for what it needs and no longer uses the network for roads, buildings and places. A developer option, not tested in the game. Reviewed. On its own the ground is bare, because the published cells hold no ground cover, so it lands together with #2533.
- **Draft #2533,** on top of #2520: the ground cover (forest, grass, fields, built-up land) and the cells that the published build leaves out, as at a coast or in the wilderness. Nothing made without a piece of the map is kept for later sessions. It also repairs two tests that are red on #2520. Waiting for its tests on GitHub and its review.
- #2483, #2484, #2488 and #2498 have been reviewed and are planned for the next wave (native 744). #2503 and #2506 have been reviewed, too, and are in the wave after that (native 745, #2517). The three Windows tests that are red on some of them come from #2440's branch and are fixed in dev.
- **Next, not begun:** the road tags of OpenStreetMap, later the heights of the trees. Of the shared road rules, the tenth piece is left: walls.
- **Local only:** a small repair of the rule for waiting blocks in #2300.
- **Not tried by anyone:** a real game with the native server.

The rows below describe each part as it was tested by itself, before it went into `dev`.

| Step | State |
| --- | --- |
| N1: build and test the native crates in CI | **In `dev`** with #2224, which contains all of #2120 and the repairs from its review. #2379, also in `dev`, closes the rest of a gap in the Rust game connection on Windows (off by default) |
| N2: compare the native with the Python server in CI, list of copied Python code | **In `dev`** with #2227. Equal for 12 terrain blocks and 1,800 ground heights. The list named 34 places where the native server was behind `dev` |
| N3, first part: repairs | **In `dev`.** #2229. Six faults, among them joins that failed at many places between about 51 and 58.4 degrees of latitude. |
| N3, second part: copies that are behind `dev` | Open. The road PRs are in `dev`, so one shared Rust version of the road rules for both servers is due now. Until then the native copy stays frozen and is behind `dev` |
| N5: seam to Python workers | **In `dev`.** #2231 and #2234. With a developer option, one Python worker makes all terrain blocks of a native session, finished instead of provisional. The files were the same as the Python server's in the comparisons with synthetic map data, among them a drive of 121 blocks. One block differed because the Python server had built it without roads and land cover. Offline only. Not tried: real Windows, a real game, real map data, the packaged programs. About 5,200 added lines with tests, more than the 2,600 at which this plan asks for a new decision. The repository owner agreed to it |
| W1, first part: elevation without Python | **In `dev`.** #2237. With a developer option the native server starts with an empty cache and downloads the usual elevation (zoom 0 to 12) itself. Files and provisional blocks were the same as the Python server's at real and synthetic places. It has not yet talked to the real tile host, only to a copy on the same computer. On real Windows only its own tests ran. Places with finer regional data still fail: 458 of 4,096 areas, among them Berlin, Paris, London, New York and Tokyo. About 3,600 changed lines with tests. No Python is removed yet |
| W1, second part: ground heights far from the player | **In `dev`.** #2253. The native server also reads the coarser elevation (zoom 0 to 9 and 11). In an independent comparison 1,370 of 1,386 questions gave the Python server's heights and 16 gave no answer, none a wrong one. A question that waits for a download no longer holds up other players. Contains the comparison tool. About 1,400 changed lines with tests |
| W1, third part: Canada's exact outline and regional lidar | **In `dev`.** #2267, #2270 and #2271. With real files the terrain and ground heights equal the Python server's in Berlin, London, Lisbon, Tokyo, New York, Sydney and a gap near Folkestone. Calculated: blocks fail on 5.37 % of the land (was 23.14 %), 58 of the 60 largest cities work (was 49). Canada up to 62 degrees north, the polar areas, Hong Kong and Shenzhen still fail. On Windows only the Rust tests ran. Not tried: the real lidar hosts, a real game. About 3,800 changed lines with tests |
| W1, fourth part: waiting for a slow host | #2271 (in `dev`) also gives up a host that sends almost nothing. Draft #2300, CI green on Linux and Windows: a block that waits for a download gives its worker back. On a computer with one block worker, a player who does not need the slow host waits 2 to 8 seconds, before it was one to two minutes. About 1,000 changed lines with tests |
| Messages about progress | Draft #2302, CI green on Linux and Windows. The server tells the game every 2 seconds that it is still working, how much is loaded, and the climate of the place. The loading line after a teleport ends after 3 seconds, before it stayed for ten minutes. Six older tests of the native server were changed for this, with the owner's agreement. About 500 changed lines with tests |
| Quick ground | Draft #2315, CI green on Linux and Windows. With the developer option for the Python worker, the native server sends raw ground when the worker is late or has failed, and the finished ground later. With a worker stuck for 10 seconds the first ground comes after 6 seconds, before it was 13. **The ground can drop under the car at the swap, by 0.95 m at one test place, and nobody has tried it in the game.** One line in the setup of the older worker tests was added with the owner's agreement. About 2,300 changed lines with tests |
| One copy of shared code | **In `dev`** with #2423: 23 copied files are gone, about 5,000 lines less. The shared Rust version of the road rules has begun with draft #2453 |
