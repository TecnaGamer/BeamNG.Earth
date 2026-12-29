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

As of 2026-12-29, 22:00 UTC. Nothing of this is merged. #2224 is on top of #2120. #2227 and #2229 are each on top of #2224.

| Step | State |
| --- | --- |
| N1: build and test the native crates in CI | Draft #2224, base `dev`: it contains all of #2120, `dev` with native 728 and the repairs from the review of #2120. CI green on Linux and Windows. An independent review found no serious fault. A module built from it gave the same results as `dev`'s in 8 million calls. The maintainers read it now and merge it themselves Version 4e74da61 is with the maintainers, who plan to put it into `dev`. It also closes a gap in `dev`'s Rust game connection on Windows (off by default). A small follow-up for the rest of that gap is ready |
| N2: compare the native with the Python server in CI, list of copied Python code | Draft #2227, on top of the new #2224, CI green on Linux and Windows, independent review without a serious fault. Equal for 12 terrain blocks and 1,800 ground heights. The list names 34 places where the native server is behind `dev` |
| N3, first part: repairs | Draft #2229, CI green. Six faults, among them joins that failed at many places between about 51 and 58.4 degrees of latitude. Merged locally with the new #2224, like #2231 to #2271; all native tests pass for each. They are published one by one after #2224 |
| N3, second part: copies that are behind `dev` | Waits until the road PRs are in `dev`. The road rules are not caught up here: their native copy is frozen, and one shared Rust version for both servers follows after the road PRs |
| N5: seam to Python workers | Drafts #2231 and #2234, CI green on Linux and Windows. With a developer option, one Python worker makes all terrain blocks of a native session, finished instead of provisional. The files were the same as the Python server's in the comparisons with synthetic map data, among them a drive of 121 blocks. One block differed because the Python server had built it without roads and land cover. Offline only. Not tried: real Windows, a real game, real map data, the packaged programs. About 5,200 added lines with tests, more than the 2,600 at which this plan asks for a new decision. The repository owner agreed to it |
| W1, first part: elevation without Python | Draft #2237, CI green on Linux and Windows. With a developer option the native server starts with an empty cache and downloads the usual elevation (zoom 0 to 12) itself. Files and provisional blocks were the same as the Python server's at real and synthetic places. It has not yet talked to the real tile host, only to a copy on the same computer. On real Windows only its own tests ran. Places with finer regional data still fail: 458 of 4,096 areas, among them Berlin, Paris, London, New York and Tokyo. About 3,600 changed lines with tests. No Python is removed yet |
| W1, second part: ground heights far from the player | Draft #2253, CI green on Linux and Windows. The native server also reads the coarser elevation (zoom 0 to 9 and 11). In an independent comparison 1,370 of 1,386 questions gave the Python server's heights and 16 gave no answer, none a wrong one. A question that waits for a download no longer holds up other players. Contains the comparison tool. About 1,400 changed lines with tests |
| W1, third part: Canada's exact outline and regional lidar | Drafts #2267, #2270 and #2271, CI green on Linux and Windows. With real files the terrain and ground heights equal the Python server's in Berlin, London, Lisbon, Tokyo, New York, Sydney and a gap near Folkestone. Calculated: blocks fail on 5.37 % of the land (was 23.14 %), 58 of the 60 largest cities work (was 49). Canada up to 62 degrees north, the polar areas, Hong Kong and Shenzhen still fail. On Windows only the Rust tests ran. Not tried: the real lidar hosts, a real game. About 3,800 changed lines with tests |
| W1, fourth part: waiting for a slow host | #2271 now also gives up a host that sends almost nothing. Draft #2300, CI green on Linux and Windows: a block that waits for a download gives its worker back. On a computer with one block worker, a player who does not need the slow host waits 2 to 8 seconds, before it was one to two minutes. About 1,000 changed lines with tests |
| Messages about progress | Draft #2302, CI green on Linux and Windows. The server tells the game every 2 seconds that it is still working, how much is loaded, and the climate of the place. The loading line after a teleport ends after 3 seconds, before it stayed for ten minutes. Six older tests of the native server were changed for this, with the owner's agreement. About 500 changed lines with tests |
| Quick ground | Draft #2315, CI green on Linux and Windows. With the developer option for the Python worker, the native server sends raw ground when the worker is late or has failed, and the finished ground later. With a worker stuck for 10 seconds the first ground comes after 6 seconds, before it was 13. **The ground can drop under the car at the swap, by 0.95 m at one test place, and nobody has tried it in the game.** One line in the setup of the older worker tests was added with the owner's agreement. About 2,300 changed lines with tests |
| Next, local only | A provisional block first when the finished one is late |
