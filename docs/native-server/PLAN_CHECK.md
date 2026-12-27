# Check of PLAN.md

2026-12-27, against dev c329067d (still the head of dev), #2120 7d546373, and the three audits. Read only; **nothing was built or run**. `PLAN-before-check.md` is the version before my edits. "Checked" means I repeated it with a command.

## Holds

| Claim | Result |
|---|---|
| Eight crates, 724 `#[test]` lines (259, 3, 19, 2, 4, 13, 178, 246) | checked, same. None is run by CI (`quality.yml`, `quality_gate.py`; nothing else names them) |
| Chain is straight, ten portions, sizes, 71 PRs | checked: each head contains the one before; added lines equal in all ten rows |
| All ten CI runs green | checked: 9 jobs green each, 4 skipped |
| All ten merge with dev without a text conflict | checked. Also portion 8 with dev and the three road PRs merged together |
| Portion 9 conflicts with #2141, portion 10 with #2161 and #2141 | checked (`specs.rs`, `pmtiles.rs`) |
| Six batches conflict with #2120, from portions 1, 2, 3, 5, 9, 10 on | checked, same portions |
| 246 = 10 + 51 + 10 + 164 + 11 | adds up; the audit's groups were not recounted |
| 9 of 76 messages handled, rest dropped at `backend.rs:188` | dispatcher read, same |
| Regression job 24 min on Windows, 16 on Linux (#2218) | checked. #2120: 23 and 19 |
| `quality.yml` runs for a PR to any base | checked: no branch filter |
| `BNE_*` and `BNGE_*` separate the keys | by reading, holds (revisit.py:655, blockcache.py:228) |
| Python table in section 8 | sums to 180,285 |
| Build on #2120 instead of a new host | found nothing against it |
| N1 as first step | holds; no open rust/* title offers it |

## Corrected in PLAN.md

1. **Size was too low.** 120 PRs counts 1,500 Python lines each, not changed lines. The 41 open batches add 105,867 Rust lines and remove 19,884 Python lines. At 1,500 changed lines the estimate is 240 to 640 PRs. D13 now asks which lines are meant.
2. **Missing work: the kernel.** About 72,600 of 157,361 non-test lines of `earthfast` are in items with Python types (PLAN-1's count; my file count: only 46 of 357 files name no Python type). Added to N9, risks and summary.
3. **15,105 Python lines** (F2, F4, F5, F7) had no size in the step tables. Added.
4. **N5 contradicted section 9.** It mixed native provisional and Python graded blocks, which number materials differently. Now the Python worker makes all blocks; the swap waits for N6 (a). The native start check must also be opened (offline only today).
5. **N8 lacked conditions:** P1 to P4, D11, F4, F5. N6 lacked F5, P4, W1.
6. **earthd.py and pools.py cannot leave the package at N8 alone.** blockworker, xproc, grading, roadsys and deckseat import pools; sharehelper imports earthd; `launcher.py:550` starts it. P1, a native share helper and the launcher change are now conditions.
7. **N1:** release profile, three crate lists (six existing crates are tested nowhere and would have made the gate red), `vendor/` left out, and a local throwaway merge with dev, because CI on #2120's branch says nothing about dev.
8. **`hostreplay.py` does not compare servers.** It sends old anchor numbers, tickets and claims as recorded, and recording needs `BNGE_HOST=on`. A real session player is part of N6.
9. **Kernel edits understated:** 48 files, +8,369/-4,430 in all. They reach players with the next rebuild of the module.
10. **Opt-in tag has a price:** testers also miss baked packs and decision archives, so their times are not representative.
11. **"Keeps nothing"** was too strong: session folder, mod and a forecast journal are written.
12. **Reading load:** 36 more batch drafts are open beside the 21 PRs and 5 batches.
13. **P2:** the worker's parent guard needs the host's process id under Wine (blockworker.py:600).
14. #2206 also conflicts with #2120 (`pmtiles.rs`); #2200, #2201, #2203 do not. #2151 is inside #2161.
15. Hosting and tools were missing from the table of what goes when. The Lua test runner and release checks are Python too.
16. D16: a draft on #2120's branch departs from the goal's rule "drafts to dev". Said so.
17. Portion table: the column counts touched files, not new ones.

## Not checked

Whether #2120 merged with dev compiles. Windows. Memory with two runtimes. The audits' run results, line overlap of batches, PLAN-1's Python sizes, whether "covered" native code behaves like dev beyond the tested cases. Conflicts among more than the pairs listed. The size range is an estimate from a ratio that includes bindings and tests.
