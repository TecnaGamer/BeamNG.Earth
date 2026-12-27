# State of the 246 Rust PRs

Read 2026-12-27, about 04:15 UTC. dev c329067d, head of #2120 7d546373, merge base 8c09ea1d (dev of 2026-12-22 00:00 -0500).
"Checked" = from commands in section 9. "Claim" = the PR text says so; not checked here. Nothing was built or run.

## 1. In short

1. **#2120 is not a superset of the PRs.** By commits it holds 61 of the 246: itself and 60 of the 77 rust PRs in #2018-#2119. It holds **none** of the 168 older PRs (#1809-#2017) by commit.
2. **By content it holds nearly all of the native-server line** (10 more PRs are 99 % in it; #2042 98 %), but of the older function ports only the parts a small offline server and launcher need.
3. **#2120 and the batches are two parallel lines.** The 12 drafts #2122-#2125, #2127-#2129, #2131-#2135 replace 164 of the 246 PRs. They do not contain the native-server line, and it does not contain them. **6 of the 12 conflict with #2120.**
4. #2120 merges with today's dev without a text conflict (checked). No Python server module is changed or deleted by it.
5. **Its CI is green, but CI never builds or tests its native crates** (section 5). All its test numbers are claims.
6. Dev changed 39 shipped Python files since the merge base. The native code is behind in **4 places** (imagery source list, World season date, New Zealand scrub, mod update in place), plus the season and credit part of the greeting (section 7).
7. **No person has reviewed or commented on any of the 287 PRs checked** (246 rust, 40 batch, #2166). The only comments are automatic path warnings. So there is no recorded maintainer decision for or against this native server.
8. The three road PRs that land first change functions the native code copied; two of them conflict with #2120 (section 6).

## 2. How the 246 relate

| Group | PRs | Count |
|---|---|---:|
| In #2120 by commit | #2018, 2023-2025, 2027, 2028, 2030, 2031, 2035-2039, 2041, 2044-2046, 2048, 2050-2052, 2055-2058, 2070, 2072-2076, 2078, 2080, 2081, 2083, 2084, 2086-2089, 2091, 2093, 2096, 2097, 2099, 2100, 2102-2104, 2106-2110, 2112-2116, 2119, 2120 (only existing numbers) | 61 |
| Same content in #2120, own last commit | #2059-#2066, #2068, #2069 (rust PRs only) | 10 |
| Replaced by one of the 12 batches | section 3 | 164 |
| In neither line by commit | #1809, 1815, 1816, 1852, 1897, 1917, 1918, 1932, 1940, 2032, 2042 | 11 |

- **The chain is straight.** 89 commits from 8c09ea1d; each PR in it contains the one before. One merge commit (b1341651, in #2070) joins the #2058 fix into the later work.
- **The 10 PRs #2059-#2069** share all but 1 commit with #2120 (#2059: all but 2). Their extra commit carries the profile fix that #2070 brings in by merge. Of #2069's 15,422 added Rust lines, 60 are not in #2120, all apparently older versions of later code. They need no separate landing.
- **#2042** (mod staging) has 3 own commits; 98 % of its Rust lines are in #2120 (`native/texdds`). It contains #2040 by commit. #2122 takes #2040 but leaves #2042 out on purpose: a failed update keeps the old profile, dev can clear it.
- **Content of the older PRs in #2120.** Share of each PR's own new Rust lines (18+ characters, not in dev) that also stand in #2120: 80 % or more for 3 of the 168 (#1846, #1858, #1987); 25-79 % for 53; under 25 % for 107; 5 have no new Rust lines. Read it as a floor: binding code and rewritten lines count as missing.
- The low ones are the world builders: road plans, decks, bridges, tunnels, vegetation, sea, rivers, shapes, far field, photos, search, routes. **They exist only behind PyO3, in the PRs and batches.**
- `native/world-server/src/host/queue.rs` is #1897, line for line. #1897 is the one worker PR left out of #2124, because 11 of 35 timeout traces differ from dev (claim in #2124).

Left over if both lines land: #1809 (plan), #1815, #1816 (licence notices), #1852 (cache probe, changes behaviour), #1897 as a Python binding, #1917 and #1932 (an original test pins the Python source of these functions), #1918, #2032 (tests), #1940 (timing tool).

## 3. Batches #2122-#2171

| Draft | Replaces | n | Conflict with #2120 |
|---|---|---:|---|
| #2122 textures | 1824, 1839, 1846, 1858, 1859, 1865, 1869, 1885, 2040 (and #1829) | 9 | **yes**, 6 files: `lib.rs`, `textureplan/core.rs`, `native/texdds` |
| #2123 routing | 1822, 1823, 1836, 1844, 1845, 1851, 1853, 1867, 1916, 1925, 1930, 1933, 1941, 1950 | 14 | **yes**: `mapcells.rs` |
| #2124 workers | 1821, 1849, 1856, 1873, 1881, 1886, 1889, 1892, 1899, 1911, 1926, 2007 | 12 | no |
| #2125 maps | 1875, 1896, 1904, 1905, 1909, 1912, 1914, 1923, 1924, 1938, 1947 | 11 | no |
| #2127 roadcore | 2092, 2095, 2101 (and #1834) | 3 | **yes**: `l0roads/flatten.rs` |
| #2128 roads | 1870, 1876, 1884, 1895, 1903, 1913, 1921, 1928, 1929, 1936, 1945, 1956, 1964, 1974, 2011 | 15 | no |
| #2129 water | 1920, 1937, 1939, 1944, 1946, 1948, 1951, 1953, 1954, 1957, 1958, 1962, 1963, 1965, 1966, 1969, 1972, 1973, 1976, 1979 | 20 | no |
| #2131 elevation | 1835, 1838, 1864, 1866, 1888, 1898, 1902, 1906, 1967, 1977, 1987, 1999, 2013, 2015, 2016, 2017, 2021 | 17 | **yes**: `float-cache`, `world-server` (`geodesy.rs`, `terrain.rs`, `resident.rs`, `lib.rs`, `Cargo.toml`) |
| #2132 ground | 1810-1814, 1827, 1828, 1887, 1922, 1931, 1935, 1952, 1959, 1975 | 14 | no |
| #2133 host dispatch | 1817, 1818, 1819, 1831, 1854, 1861, 1871, 1879, 1907, 1943 | 10 | **yes**: `transport/src/lib.rs`, `wire.rs` |
| #2134 launcher | 1820, 1825, 1830, 1833, 1837, 1847, 1848, 1850, 1855, 1857, 1862, 1863, 1868, 1872, 1874, 1877, 1878, 1880, 1882, 1890, 1893, 1894 | 22 | **yes**: `native/launcher` (4 files) |
| #2135 launcher 2 | 1900, 1901, 1908, 1910, 1915, 1919, 1927, 1934, 1942, 1949, 1955, 1960, 1961, 1968, 1970, 1971, 1981 | 17 | no |

- The lists are from the drafts' own "Replaces" text. Line comparison supports them: for 158 of the 164, 95 % or more of the PR's new Rust lines stand in that batch. Lower: #1865 93 %, #1822 93 %, #1819 92 %, #1839 82 %, #1836 74 %, #1875 61 % (changed when combined).
- **The later drafts #2140-#2171 and #2207-#2219 replace no rust/* PR.** They are new function ports with PyO3. #2166 replaces #1860. None of them conflicts with #2120.
- All original PRs stay open; the drafts say so. All 40 batch/* PRs are drafts, while all 246 rust/* PRs are marked ready.
- A conflict check is pairwise and textual. The conflicts are mostly two versions of the same extracted core. For `native/launcher`, `world-server`, `transport` and `texdds` one version must be chosen.
- #2023 warns of this itself: applying it together with #1817 gives two add/add conflicts, and its transport version (with worker wake-ups) should be kept.

## 4. What the maintainers said

- Reviews: none. Comments: 125, all by the path bot (github-actions). Review comments: none. On #2120 the bot flags 313 files as needing "the maintainers' full security read before anything from this PR is run, built or merged".
- PR texts say "Human review pending". They are from the owner's account but written by an assistant; treat them as proposals, not as decisions.
- **#1809** is the goal document (`docs/RUST_MIGRATION.md`, `docs/RUST_ADAPTERS.md`, a source inventory tool). It wants:
  - 100 % Rust for server, launcher and helpers; no Python, bytecode, PyO3 or PyInstaller in either package;
  - only required game and UI adapters and audited libraries kept;
  - many small PRs in seven steps: measure, terrain, builders, data and workers, server, launcher, packaging;
  - exit checks: both release packages listed file by file, in-game tests on both systems, a rollback build.
  It is not merged. It stops at #1974 and does not describe #2018-#2120 or the batches.
- Owner, issue #9, 2026-10-20: he has been porting the Python code to Rust.
- Owner's repeated answer in reviews of other people's PRs: new server logic goes into `native/earthfast`, Python is only glue, no Python copy beside the Rust. Same in `CONTRIBUTING.md:34` and `docs/AI_AGENT_GUIDE.md:39-40`.

Rules in the repository that the plan must settle with a maintainer:
- `CONTRIBUTING.md:34` names `native/earthfast` as the place. #2120 adds separate crates and copies logic that still runs in Python. That is the "second copy" the guide forbids, for as long as both ship.
- `CONTRIBUTING.md:130`: one topic, small diffs. #2120: 317 files, +70,347/-4,439.
- `CONTRIBUTING.md:132`: rebase, never merge dev into the branch. The ledger says the opposite (merge dev, no force push).
- `CONTRIBUTING.md:136-137`: explain lock files and dependencies. #2120 adds 8 lock files (1,964 lines).
- **Add-ons:** the packaged app runs a companion add-on's Python file with its own Python (`launcher.py:562`, `docs/ADDONS.md:631-633`). Dropping Python removes that feature or needs a replacement. #1809 does not mention it.
- Maintainers take PRs in groups ("outside train", "take of #N" commits in dev), not by the merge button.

## 5. CI

| Set | Green | Failed | Cancelled | Running |
|---|---:|---:|---:|---:|
| 246 rust/* heads | 163 | 13 | 70 | 0 |
| 40 batch/* heads and #2166 | 40 | 0 | 0 | 1 (#2219, Windows regression, at 04:15 UTC) |

- **#2120: all 9 jobs green, both systems.** Of its 61 PRs 59 are green. #2027 and #2073 failed on a Lua memory limit ("20,000 tree rows checked: 16.8 / 17.7 KB of garbage").
- The same limit (`mod/tests/test_townsigns.lua:105`) is the logged failure in #1823, #1857, #1884, #1907, #1919, #1981 and #2095; #1844 failed in a similar garbage check. #1980 and #2032 both edit that test. #1852, #1870 and #2092 failed in one Python test each (`test_germany`, `test_plancache`, `test_process_lifecycle`). None was run again.
- Cancelled runs were never repeated: #1809 and most of #1905-#1977. Their batches are green.
- **What green means for #2120:** `quality.yml` and `tools/quality_gate.py` run cargo only for `native/earthfast`, `radio`, `weathersynth`, `wxrelay` and `serverlist`. `world-server`, `world-host`, `transport`, `elevation`, `launcher`, `texdds`, `float-cache` and `ground-query` are named nowhere. The checks show only that the existing Python product still works with the branch.
- First need for the native line: a CI job for these crates on Linux and Windows. #2018 says Windows execution was not tested; #2120 reports 242 launcher and 243 host tests on Linux (claims).

## 6. Merge with today's dev

- **#2120 + dev: no text conflict** (`git merge-tree`). Files changed on both sides: `core.lua`, `test_core_robustness.lua`, `earthfast/src/lib.rs`, `snow.rs`, `snowpack.rs`, `bin/snowpack_build.rs`.
- Not built. Risk: `world-host/src/lib.rs:45-57` includes earthfast's `snow.rs`, `snowfield.rs` and `snowpack.rs` by path. dev changed the snow physics (ice sublimation; `snow.rs` +158/-1) and the self-test numbers. So the native server follows dev here by itself, but fixed expected snow values in its tests may fail.
- 5 older PRs conflict with dev: #1959 (`surface.py`), #1954 (`vegetation.py` and its test), #1931 (`imagery.py`), #1878 (`earthargs.py`), #1877 (`srvrestart.py`).
- 5 batches conflict with dev:

| Batch | Conflict | Ported function that dev changed |
|---|---|---|
| #2132 | `imagery.py`, `surface.py` | `surface.classify` |
| #2129 | `vegetation.py` | `_conifer_share`, `Vegetation._build` |
| #2134 | `earthargs.py`, `srvrestart.py` | `build_parser`, `view` |
| #2140 | `install.py` | `install_mod`, `_clear_tree` |
| #2167 | `parking.py` | `curb_spots` |

  #2133 merges clean, but dev also changed a function it edits (`Connection.dispatch`). The batches say "no ported function changed on dev". That was true for 8c09ea1d and is no longer true for these six.
- Native version numbers: dev is now at 704; the older batches still carry 703. The maintainer sets it at merge.

### Road PRs that land first, against #2120

| PR | Text conflict | Python it changes that native code copied |
|---|---|---|
| #2161 | `pmtiles.rs` | `grading.profile_sigma`, `profile_median` and the class table, where a road follows the land (native `roads/policy.rs`); `pmtiles.Reader.query`, which now follows long roads over more tiles (`map_archive.rs`, `map_store.rs`); `level_ranges`, only for hosts that pass refined spans to `roads/levels.rs` |
| #2141 | `specs.rs` | `_road_specs`, `_spec_prm`, `dual_carriageways`, `_measured_widths`, `_regional_unpaved_made`, `home_copy`, `_tapers` (native `roads/specs.rs`, `pairing.rs`, `measured.rs`, `regional.rs`, `home.rs`) |
| #2136 | none | `roads.ground_parts`: a road now stops where its lengthened tunnel begins. The native split (`roads/levels.rs`, `cut.rs`) uses the map's ends |
| #2213 | none | `heightmap.ChunkCache` (native has its own window); output unchanged by its title |

## 7. Python source of the native code, and what dev changed since 8c09ea1d

dev, shipped Python: 39 files, +3,406/-271 lines; 4 are new (`hklamps.py`, `bridgerailings.py`, `hkbuildings.py`, `nvdb_markings.py`), 35 edited. Mapping: PR contents, shared function names, module comments. It is by hand where a module has no PR of its own.

### Native code that is behind dev

| Native module | Copied from | dev change (whole file) | Effect |
|---|---|---|---|
| `world-server/src/server_flags/convert.rs:6` | `server/earthargs.py` `IMAGERY_SOURCES` | +3/-2 | 10 German sources missing (`de_hamburg`, `_bremen`, `_sh`, `_mv`, `_bb`, `_st`, `_sn`, `_th`, `_saarland`, `_rp`). The native list does not know them |
| `world-server/src/server_flags/schema.rs:136` | `earthargs.py` `build_parser` | same | help text of `--season` is old |
| `launcher/src/restart_view.rs:220-254` | `server/srvrestart.py` `view`, `SERVER_KEYS` | +20/-1 | no `seasonDate`; `season_date`, `season_mode` missing. The new World date is ignored |
| `world-host/src/world/welcome.rs:99` | `server/earthd.py` greeting | +38/-8 | passes `season` through; the fixed-date to "auto" rule must come from the caller. No forest-type credit line |
| `world-server/src/terrain/cover.rs:190-207` | `server/surface.py` `classify` | +22/-11 | New Zealand scrub (class 20) must become bush; native still gives the dusty layer. Wrong terrain material there |
| `texdds/src/update.rs:46-60` | `install.py` `install_mod`, `_clear_tree` | +61/-19 | dev now updates in place, so `main.level.json` never disappears while the game runs. Native renames the whole mod folder away and back: the fault dev removed |

### Source file changed in dev, copied part not

| Native | Python | dev change | Checked |
|---|---|---|---|
| `terrain/roads/{specs,layer,attributes,dimensions,pairing,levels,flow,junctions,surfaces,regional,urban,bends,connectors}.rs` | `server/roads.py` | +173/-20 | changed: `_road_specs_kept`, `_cell_memo`, `extras`, `walk_drive_ranges`, `drape_walks`, `_tunnel_chunks`, `build_tile`, `collider_boxes`. None is copied |
| `terrain/roads/europe.rs` | `europewalks.py` | +46/-17 | only `mapped_walk(s)` and new names; `enabled`, `country_for` unchanged |
| `world-host/src/cover/npz.rs`, `map_store.rs` | `mapdata.py` | +46/-0 | additions for Hong Kong only |
| `world-server/src/host/*.rs`, `rebase.rs`, `terrain/zoom.rs`, `world-host/src/world/{pose,prepare,first,follow,provisional}.rs` | `earthd.py` | +38/-8 | changed: start-up, road tile build, credits, greeting, `main`; not tickets, poses, anchors |
| same, `host/control.rs` | `blockworker.py` | +79/-27 | road, sign, radar and far-cell jobs only |
| `world-host/src/world/winter.rs` | `season.py` | +6/-3 | native has no season grading; only the date rule above |

### Python source unchanged in dev (0 lines)

| Native | Python |
|---|---|
| `world-server`: `cpu_detection`, `cpu_split`, `placement` | `cpupin` |
| `membudget*`; `host/pool`, `queue`; `host/late`; `host/control`; `host/sweep`, `world-host/leases` | `budget`, `memwatch`; `pools`; `latework`; `v2host`; `streamleases` |
| `host/profiler*`; `host/stream`; `earthfast/transport` | `runtimeprofiler`; `protocol` |
| `geodesy`; `gravity*`; `staging`; `server_flags/paths` | `geodesy`; `gravity`; `staging`; `apppaths` |
| `terrain.rs`, `lattice`, `relief`, `resident*`; `world-host/elevation/*` | `heightmap`, `blockcache`, `dem`; `dem`, `mtarchive`, `mtrelease`, `missindex` |
| `terrain/roads.rs`, `preview`, `policy`; `wall*`, `measured`, `widths`; `lanes` | `l0roads`, `grading`; `roadwidth`; `roadlanes` |
| `world-host`: `climate`; `map_archive`, `map_layers`, `map_bytes`; `road_tiles` | `climate`; `pmtiles`, `overture`, `overturepick`; `overture` |
| `weather/*`; `pack/*` | `weather`, `snow`, `snowcover`, `snowroad`; `snowpack`, `snowfield` |
| `native/launcher` (rest) | `launcher.py`, `start.py`, `gameinstall`, `experimental`, `localization`, `bmplaunch`, `privacyregion`, `childenv`, `netfetch` |
| `native/texdds` plan, stage, stamp | `modtextures` |

So drift in the copied parts is small after five days, because most dev work was in builders the native server does not have yet. Finding it took a function-by-function comparison; nothing in the repository would have reported it. Each native copy needs a test that fails when its Python source changes, or the Python must go at the same time.

## 8. What follows for the plan

1. **Keep the #2120 line as the server program** and the batches as the source of world-builder kernels. Do not write a second host.
2. Decide the winner for each doubled core before either line lands: #2131, #2133, #2134, #2122, #2127, #2123 against #2120. #2133 and #2131 matter most (transport, terrain).
3. #2120 is too large to review as one PR. The chain is already cut into steps that each contain the previous one, so it can land in order: #2018, #2023, #2024, #2025 and so on. Each step needs a new diff against dev once the one before is in.
4. Before anything lands: CI job for the native crates; the 6 stale rows in section 7; re-check after #2161 and #2141.
5. Ask the maintainers: is a separate native server wanted beside `native/earthfast`; may two copies live side by side for a time; what happens to Python add-ons; which PRs may be closed as contained (60 in #2120, 10 with the same content, 164 in batches).

## 9. How this was read

- PR heads, commits, checks, comments, reviews: `gh api` GET. Containment: a PR's head commit is in the other PR's commit list. Raw data in `prwork/` (`open.tsv`, `commits/`, `ci.tsv`, `content.tsv`, `merge.txt`, `modmap.tsv`).
- `git fetch origin <branches>` without refspec in `nh`. This also updated `refs/remotes/origin/*` in the shared repository; no local branch changed.
- Merges: `git merge-tree --write-tree`, objects in a private folder, since deleted. Every head against c329067d, #2120 against every batch and the four road PRs.
- Python changes: syntax tree of every function and top-level name, 8c09ea1d against c329067d. A change inside a data file or a table read at run time would not show.
- Not checked: behaviour, speed, memory, output equality, whether the merged tree compiles, conflicts between more than two branches.
