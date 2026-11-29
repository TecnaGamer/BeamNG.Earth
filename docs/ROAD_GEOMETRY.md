# Road geometry

Bridges, carriageways, the vertical solver, and the delineators and rumble strips along them.

## Bridge headroom policy (1.5.4)

Road crossings target **6 m of usable space below the lowest deck girder**, plus a
0.15 m tolerance. The top of the bridge is therefore 8.35 m above the lower road
with the current 1.2 m slab and 1 m girders. `DECK_ROAD_CLEAR` is derived from the
mesh dimensions rather than an unrelated deck-height number. This provides an
explicit envelope for tall road vehicles such as semi-trucks and trailers; it is
not a promise for arbitrarily tall modifications or raised equipment.

The solver keeps full height for 20 m along the bridge in either direction from
a modelled road crossing before tapering the requirement. This covers a road
corridor rather than a single point; it is a fixed allowance, not a surveyed
footprint calculation for every skew angle and road width. Both vertices around
off-sample crossings/corridor edges receive the requirement. Profile smoothing
and overlapping-deck merging cannot remove an already feasible clearance floor.
Existing approach grading uses the same derived deck clearance automatically.
Explicit water/navigation requirements retain their own clearances.

## Constraints and diagnostics

Abutment heights, genuine at-grade ramp junctions and the existing maximum grade
remain authoritative. Forcing an otherwise impossible span upward would recreate
the steep wedges and approach obstructions that 1.5.4 already fixed. Major-road
approach fills remain subject to the existing exclusions. If a modelled road
crossing cannot meet the target, `earthd.roads` logs `bridge clearance below 6.0 m
target` with the bridge part and its modelled headroom. It does not silently claim
success, remove the bridge, or steepen the approaches to make a numerical check pass.

The diagnostic checks the final road-crossing profile corridor, excluding the
existing near-abutment at-grade junction cases. It is not a spatial collision
audit of every triangle, pier, truss, terrain object, missing crossing or AI route.
The lower-road datum is the graded elevation sampled at the crossing. Sloped
lower roads, very wide/skewed crossings, additional structures and incomplete map
data still require spatial and in-game validation. Closed/unresolved bridge chains
also cannot provide a universal clearance guarantee.

## Verification

`server/tests/test_bridge_clearance.py` covers the derived policy, interpolation
between deck samples, a full clearance corridor, actual generated slab/girder
vertices and triangle indices, overlap merging, stacked decks, existing approach
grading, water requirements, real at-grade junctions, bounded short-span slopes
and diagnostics for an impossible crossing. The existing bridge, grading, tunnel,
navigation and worker tests accompany these checks in the proposed CI workflow.

These are automated geometry checks. Before treating this as a release guarantee,
drive a stock semi-truck with a tall box trailer beneath and across representative
overpasses and stacked interchanges, at both approaches and after streaming/rebase.
Check all travel lanes, slope transitions, piers/trusses and collision activation;
compare against the unchanged 1.5.4 build. This PR does not modify or rebuild the
existing 1.5.4-beta executable: using the change requires a build of the patched source.

## Coupled carriageway height solver

The opt-in carriageway planner now solves its existing quadratic objective in
Rust, with hard linear constraints for grade, vertical curvature, height bounds,
junction equality and crossing clearance. Roads and bridge decks continue to
consume the same region profiles. Network discovery, class limits, OSM layer
ordering and bottom-up level staging remain in `server/grading.py`.

The previous penalty iteration could stop without satisfying its constraints.
For example, a feasible synthetic five-level corridor left an 11.14 m height
bound error, despite completing within its budget. A port of that iteration
would preserve the error. The new kernel keeps the objective and replaces the
penalty treatment with a constrained quadratic program.

## Numerical implementation

`server/carriageways.py` packs the inputs and validates per-chain array shapes.
The PyO3 boundary validates indices, dimensions and numerical parameters, owns
the inputs, and releases the GIL for the solve.

An O(n) bandwidth-two Cholesky solve handles profiles whose unconstrained optimum
already satisfies all constraints. Otherwise, Clarabel 0.11.1 solves a sparse QP
with its native Rust QDLDL backend. No Python optimizer or BLAS installation is
required at runtime. The objective has at most three upper-triangle entries per
sample; each constraint has at most three entries. There is no dense inverse or
dense matrix sized by the number of junctions. Factorization fill still depends
on the topology; sparse assembly does not imply a linear memory bound for every
possible network. One solver thread is used per request.

Diagnostics report the solver status, iteration count, elapsed time, sparse
matrix/factor sizes and independently measured constraint residuals. Grade and
curvature residuals use slope and inverse metres; height, junction and clearance
residuals use metres. `feasible` retains the planner's existing acceptance
tolerances (2% + 0.001 m per grade step, 5% + 0.0001 m per second difference,
0.02 m for heights and couplings); normal solved cases are substantially tighter.
`converged` additionally requires a solved/almost-solved optimizer status.

The region keeps its shared 30 s budget (`BNE_CW_BUDGET_S`), with a 150-iteration
cap per solve. Setup/factorization and individual optimizer iterations cannot be
preempted mid-operation, so this is a cooperative time limit. Exhausted or
infeasible results are explicit. Infeasibility certificates are never interpreted
as road elevations. The grading consumer falls back to its existing rules on an
unsolved region, marks the build incomplete, and does not persist its region or
dependent plans. Later reads of a failed memoized region also mark the build
incomplete. Cross-level junction pins are bounds rather than high-weight targets.

## Reproduction

Build the native module (API 153) before running the server tests:

```sh
python -m pip install scipy  # independent test reference only
python tools/build_native.py
python tools/run_tests.py test_carriageway_solver test_crossings test_bridge_clearance test_bridge_junction_surface test_bridgeprofile test_bridge_scenarios test_approaches test_deckjoins test_road_seams test_bake_formats test_plancache
python tools/benchmark_carriageways.py --repeat 5 --output build/carriageways.json
```

`test_carriageway_solver` enables the opt-in planner in its own test process. It
includes an independent dense unconstrained solution, analytic scalar/junction
solutions, three seeded comparisons against SciPy SLSQP, six larger synthetic
workloads, invalid inputs, redundant equations, infeasibility, budget exhaustion,
concurrent repeatability and grading/cache integration. SLSQP is a test reference,
not a runtime fallback. The module is included in `tools/quality_gate.py`.

To compare the old solver, use an unchanged checkout of `8a0165ce` (with its own
native module) and point the same workload generator at it:

```sh
python tools/benchmark_carriageways.py --server-root /path/to/baseline --repeat 5 --output build/carriageways-baseline.json
```

All benchmark inputs are deterministic synthetic arrays. They do not establish
survey accuracy, in-game collision quality or driving frame rate. The existing
bridge-junction tests also exercise the documented Swiss solved-geometry fixture;
that fixture is not an independent elevation survey.

## Offline measurements

Windows, Intel Core i5-10600, Python 3.10.11, NumPy 2.2.3, SciPy 1.15.3; native
`--release` build. Medians of five sequential server-only calls per workload,
without BeamNG or its audio/UI. The baseline is `8a0165ce`. Raw timings and residuals are in
[`research/2026-11-06-carriageway-solver.json`](research/2026-11-06-carriageway-solver.json).

| Synthetic workload | Samples / couplings | Baseline ms | Native ms |
| --- | ---: | ---: | ---: |
| Coarse profile | 501 / 0 | 0.630 | 0.094 |
| Long profile | 12,001 / 0 | 13.596 | 2.972 |
| 150 chains, shared junction | 12,150 / 149 | 35.350 | 140.579 |
| 150 chains, redundant junctions | 12,150 / 297 | 37.891 | 141.045 |
| Five-level corridor | 1,505 / 28 | 239.133 | 26.683 |
| Shallow overlap | 802 / 161 | 1,169.733 | 23.386 |

The constrained solver is slower on the two equality-only networks. The old
method already met the planner's acceptance tolerance there. This change does
not claim a speedup for every topology.

On the five-level corridor, the baseline had 11.1353 m maximum bound error,
0.134908 excess slope and 0.0108790 excess inverse-metre curvature. On the
shallow overlap it had 0.377641 m bound error and 0.000669611 excess curvature.
All five residual metrics of all six native results are below 1e-5, with bound
errors below 2e-14 m in these runs. The old and new times on failing baseline
cases are elapsed-workload comparisons, not equal-accuracy optimizer benchmarks.

The Release validation passed 182 tests across 11 solver/geometry/cache modules,
plus the Rust banded-factor unit test. An additional run of eight geometry
modules with `BNE_INTERCHANGE=1` passed (149 tests). The wider 39-module Python
foundation run attempted 669 tests: 37 modules passed; `test_cache` had two
Windows symlink privilege errors and all three `test_process_lifecycle` fixtures
timed out waiting for `guard.json`. Those same failures were observed before this
change. This is not a fully green foundation gate or a Linux/gameplay result.

## Cache and rollout

`PLANS_FORMAT` increases from 12 to 13 because opt-in profiles change. The default
bake fixture still produces `58caeaab0f182f42f4d8028923d80a873c45750d`, the same
digest observed on the unchanged baseline on this machine. The checked-in format
12 golden already differed from that baseline output; the format 13 golden was
refreshed explicitly. Facts format 4 and its digest are unchanged.

The feature remains opt-in through `BNE_INTERCHANGE=1` and `BNE_CARRIAGEWAYS=on`.
This change does not implement the complete proposal in #627, infer missing
topology/layer tags, impose tangent continuity across different chains or resolve
contradictory map constraints. No BeamNG runtime validation was available for
this contribution. Source builds and CI must rebuild earthfast for API 153;
generated native binaries are not included in this contribution.

## RFC: one vertical solver for the graded roads

> **Status (2026-11-22):** step 1 (these grade metrics, no plan change) is merged. The solver itself is superseded by the approved road system rewrite (`BNE_ROADSYS`, one vertical profile per carriageway component over ground and structure; see docs/ARCHITECTURE.md). Its lessons (star ties per node, one-sided corridor bands, deck-part joints are not abutments, cap width = deck half width + road half width, floors past dip ramps, soft L1 grade ceilings) are carried into that design, and these metrics feed its quality checks.

Status: proposal, 2026-11-16 (zolaski333). Nothing here is implemented; step 1 below is the first PR it asks for.

## The problem

A ground road's height is decided by a chain of passes in `grading._Planner._make_cell_roads`, each changing
`Plan.z` in place, in a fixed order, after the profile from the DEM (`plan_roads`):

| # | pass | default | what it wants |
|---|---|---|---|
| 1 | abutment fills, chains / pins | on | continuity onto decks and across cells |
| 2 | `couple_neighbours` | off | parallel roads at matching heights |
| 3 | `snap_junctions` + `junction_pads` | on | branches meet at one height, a node on one plane |
| 4 | `_ease_coarse` | off | smoother where the DEM is coarse |
| 5 | `_lift_approaches` | on | approaches raised so decks clear the roads under them |
| 6 | `_apply_carriageways` | on | motorway carriageways as one profile (already a QP: PR #814) |
| 7 | `_lower_underpasses` | on | roads dipped under low overpasses |
| 8 | `snap_junctions` + `junction_pads` again | on | side roads after 5 and 7 moved their roads |
| 9 | `_pin_cw_ends` (+ `snap_junctions`) | on | carriageway ends back at the deck after the passes |
| 10 | `ramp_envelope` | on | no step, no ramp over `RAMP_GRADE` round a raised road |
| 11 | `grade_guard` | off | grade ceilings ("it changes every road") |
| 12 | `share_corridors` | on | touching carriageways agree in height |
| 13 | `weld_continuations` | on | a way cut at side roads meets itself |
| 14 | `snap_junctions` a 4th time | on | the side roads after 12 and 13 |

Then hairpin widening, rounded corners and rail beds, which read the heights but do not decide them.

Every rule is right on its own. The trouble is how they are combined:

- **Later passes undo earlier ones.** Junction snapping runs up to four times because 5, 7, 9, 12 and 13 move roads it
  had joined. The comments record the cases: alleys 3.5 m over the street a dip lowered (Haven Street, 2026-10-28),
  carriageway ends pulled off their decks by the passes after them (`_pin_cw_ends` exists for that).
- **The order is the model.** Whether a ramp limit or a clearance wins depends on which pass ran last, not on which
  matters more. Moving a pass, or adding one, changes roads everywhere, which is why `grade_guard` is still off.
- **Failures are silent.** Each pass is wrapped in `except Exception` ("rather than no grading": 39 `_caught` in
  `grading.py`), so a pass that fails leaves the plans half done with no sign in the result.
- **Fixes stay local.** `grading.py` is 8,072 lines with 360 module constants and 77 `BNE_*` switches; 160 commits
  touched it from 2026-11-01 to 11-16. Each fix is a threshold or a new pass for the place it was found at, and the
  next report is often the same family of bug somewhere else (junction steps, ramp kinks, decks too low, roads sinking
  over tunnels).

This is not a complaint about the rules: they hold a great deal of what the map and the DEM leave out. It is about
solving them one after another instead of together.

## The proposal

Solve every graded ground road of a planning cell, and its margin, in **one constrained least-squares problem**. This
generalises the carriageway solver (`native/earthfast/src/carriageway_solver.rs`, Clarabel + QDLDL, PR #814) and the
underwater tunnel floors (PR #822), which already do this for their own roads.

**Unknowns.** The heights of every plan's samples, every `PROFILE_STEP` (2 m), as today.

**Objective** (quadratic):
- data: `w_dem(class, DEM quality) * (z - dem)^2` per sample (lidar weighted higher than the 30 m model, `_ease_coarse`
  becoming a weight);
- smoothness: `w_curv(class) * (second difference)^2` per sample, the design speed's curvature (it replaces the Gaussian
  `profile_sigma`, so σ 12 m / 5 m become weights, tuned to give the same profiles on open roads);
- coupling of roads alongside each other (`couple_neighbours`, `share_corridors`): `w_pair * (z_a - z_b - gap_fall)^2`.

**Hard constraints** (linear):
- junctions: the branches' samples at a node equal (or on one plane through the node with a bounded tilt: `junction_pads`);
  a way cut at its side roads equal at its own ends (`weld_continuations`);
- decks and portals: a road's end at an abutment or portal equal to the deck's / floor's height, which stay inputs
  (`BridgeProfiles`, `TunnelProfiles`) in phase 1 (`_pin_cw_ends`, abutment fills);
- clearance: a road under a deck at most `deck - DECK_ROAD_CLEAR`, the deck's approach at least what clears the road
  under it (`_lift_approaches`, `_lower_underpasses`, `bridge_lifts`);
- grade and curvature ceilings per class (`ramp_envelope`'s `RAMP_GRADE`, `grade_guard`'s ceilings);
- bounds: cuttings and fills no deeper than the walls allow (`wall_max_h`), tunnel cover kept.

Passes 3, 5-14 become rows of this one problem; there is no order between them any more. The outputs stay `Plan`s
(`xy`, `z`, `half`, `abut`, `cut`, ...), so `grade_points`, the road meshes, sidewalks, decks, signs and the navgraph do
not change.

**What stays heuristic.** The discrete decisions cannot go into a QP and stay rules, run before the solve as today:
who is over whom (layers, `gradesep`), whether a road dips or the deck rises (the `UNDER_*` / `UNDER_LIDAR` rules),
tunnel lids and open sections, ungraded keep strips, the deck heights themselves. The solver removes the conflicts
*between* the continuous rules, not the need to guess 3D from a 2D map: bugs from wrong layer tags or a missing bridge
stay what they are.

**Infeasible means said.** An infeasible or unconverged solve is logged with the cell, the constraint rows that
conflict and their places, the cell falls back to today's passes and is marked incomplete (not persisted), as the
carriageway solver does now. Contradictory data becomes a report with coordinates instead of a hump.

## Size and speed

Measured 2026-11-16 (PR #1344's branch, central Athens 38.0446, 23.7371, one road tile, plans made every run):
the tile's planning took 2 cells' plans and 3 road stages (one neighbour's, one level deep), 20.7 s of CPU, of which
the densest cell's road stage 10.4 s. So the region a cell depends on is already small; the solve has to fit in a
budget of that order.

A dense cell holds a few thousand plans of a few dozen samples: 10^4-10^5 unknowns. The objective is banded per road
(three entries per sample), junctions and couplings add a few entries each, so the KKT system is sparse; QDLDL's fill
depends on the junction graph and has to be measured, not assumed (step 1). If a whole cell is too big, the cell splits
by its junction graph's components with the roads at the cut pinned, as `CLIP_MARGIN_M` pieces are pinned now.

## Determinism and seams

As today: a cell plans its own roads plus `CLIP_MARGIN_M` of each beyond its box and keeps only its own box
(`trim_plan`), so two cells solve overlapping pieces of the same road. The solve must be a pure function of the cell's
inputs (sorted feature ids, fixed solver settings, one thread per solve) so the plans stay the same in any order, on
any thread (`test_plan_order`). Seams: the proposal pins the piece beyond the box to the DEM's profile at its far
end, so two neighbours agree within the margin's smoothing; step 1 measures the step at cell edges against today's,
and step 2 the solver's.

## Validation

One script, run on `docs/benchmarks.json`'s places plus a held-out set, both ways, reporting per place:

- junction mismatch: max |z| difference between branches at a node;
- grade and curvature over each class's ceiling (count, worst);
- clearance under decks below `DECK_ROAD_CLEAR` (count, worst);
- deviation from the DEM / lidar (median, p95), and cut / fill volumes;
- bumpiness: second difference per 2 m, p99 (the 2026-10 numbers: 0.17 -> 0.027 m);
- seam step at cell edges;
- planning CPU per cell.

The solver replaces the passes when it is no worse on every metric at every place and better on junction mismatch,
grade and clearance, and its CPU stays within today's per cell.

## Steps

1. **Metrics, no change** (one PR): the validation script above on today's passes, so there is a baseline.
2. **Shadow solve** (`BNE_VSOLVE=shadow`, off by default): the solver runs beside the passes, its result only measured
   and logged; plans unchanged. Junctions, decks, clearance and grade first; couplings after.
3. **Opt-in** (`BNE_VSOLVE=on`): the solver's plans used, the passes as the fallback. Driven in game on the benchmark
   places; `PLANS_FORMAT` bumped by the maintainer.
4. **Default on**, then the passes it replaces removed one PR at a time, with their tests rewritten as constraint tests.

Each step is small enough to review and revert. Steps 1-2 change no plan.

## Questions for the maintainer

- Is replacing the pass chain something you want at all, or would you rather keep the passes and add guards?
- The carriageway solver owns motorway families now: grow it into this, or a new kernel beside it?
- Which places should be the held-out set?
- Should rail beds and tunnel floors join the same problem later, or stay their own solves pinned at the shared points?

## Balises de rive — recherches et réglages v4

29 octobre 2026. Complément au prototype Europe v3, base publique 1.7.1-beta.
Les modèles de balises restent sans collision.

## Pourquoi elles manquaient en Allemagne

La v3 tirait au sort 35 % des seules routes `primary`/`secondary` longues
d'au moins 250 m, puis utilisait 90 m d'intervalle. Toutes les petites portions
cartographiques et les classes `tertiary`/`unclassified` étaient exclues.
La photo fournie de la B427 à Winden sert de référence visuelle, pas de statistique.

La v4 sépare **présence sur le réseau** et **espacement là où des balises sont
installées**. Un espacement réglementaire ne fournit pas un taux national.
Les guides GeoGuessr aident à reconnaître les silhouettes ; aucune fréquence
numérique n'est inventée à partir de ces guides. Les références numériques
ci-dessous viennent de documents d'administrations ou de manuels de signalisation.

## Profils ajustés

Le tableau décrit le décor inféré au sol, hors agglomération, bretelles,
autoroutes et giratoires. « Principales » signifie ici `primary`/`secondary` ;
« régionales » ajoute `tertiary` ; « rurales » ajoute `unclassified`.
Ces correspondances avec les réseaux administratifs sont des approximations.

| Pays | Éléments sourcés | Réglage du prototype |
| --- | --- | --- |
| Allemagne | StVO, signe 620 : 50 m normalement, resserrement en courbe. | Toutes les classes rurales revêtues ≥ 3,5 m, deux côtés, 50 m. Aucun tirage de présence ni seuil de 250 m. |
| Autriche | Carinthie 2019 : schéma à 33 m ; recherche ministérielle : routes importantes, sans garantie sur tout le réseau local. | Régionales revêtues ≥ 4 m, 33 m. |
| Suisse | Directive de Lucerne : généralement 50 m, moins selon courbes et visibilité. | Régionales revêtues ≥ 4 m, 50 m. Source cantonale, pas inventaire national. |
| Tchéquie | BESIP : 50 m sur les parties droites. | Rurales revêtues ≥ 3,5 m, 50 m ; tableau de courbes slovaque utilisé comme approximation. |
| Slovaquie | TP 105/2022 : implantation continue ; 50 m puis 40/30/20/10/5 m selon le rayon, côtés opposés. | Rurales revêtues ≥ 3,5 m, même tableau. Réflecteurs fixés aux glissières non ajoutés ici. |
| Danemark | N41 : normalement 100 m, rapprochement en courbe. | Régionales revêtues ≥ 4 m, 100 m. |
| Pologne | GDDKiA : notamment routes nationales et de voïvodie ; 100 m normalement, moins en courbe. | Régionales revêtues ≥ 4 m, 100 m. |
| Espagne | OC 309/90 et projet de Bizkaia : 50 m en ligne droite, densité accrue en courbe. | Régionales revêtues ≥ 4 m, vitesse connue ≥ 60 km/h ; tableau de courbes adapté. Hectomètres non numérotés. |
| Italie | DPR 495, art. 173 : besoin de guidage, continuité sur le tronçon équipé, maximum 50 m droit. | Régionales revêtues ≥ 4 m, vitesse connue ≥ 60 km/h ; courbes 6/8/12/20/30/50 m. |
| Suède | VGU 2015 et NVDB : 50 m droit, critères de vitesse, trafic et éclairage. | Principales ≥ 5,5 m, vitesse connue ≥ 80 km/h, éclairage connu exclu ; 25 m en courbe. Références historiques, pas certification des dernières VGU. |
| Norvège | N300 de 2012 : réseau principal rapide ou salé, non éclairé ; 50/25/10 m et extérieur seul dans les courbes très serrées. | Principales ≥ 6,5 m, vitesse connue ≥ 80 km/h, éclairage connu exclu. Tableau historique repris ; trafic et salage inconnus. |
| Islande | Vegagerðin 2.1 : axes principaux et liaisons fréquentées à 50 m des deux côtés ; petites routes à 100 m d'un côté. | Principales : deux côtés/50 m. Tertiaires et non classées : un côté/100 m ; largeur ≥ 3 m, gravier admis, éclairage connu exclu. Classes utilisées à défaut du trafic. |
| Royaume-Uni | TSM4 §15 : marqueurs de danger d'emploi local ; guidage aussi par lignes de rive et plots réfléchissants. | Suppression des rangées systématiques en ligne droite ; maintien des marqueurs locaux de virage v3. |
| Irlande | TSM6 §6.22 : usage là où nécessaire ; potelets possibles quand les plots de chaussée ne conviennent pas. | Emploi local en virage avec modèle irlandais. Aucune assertion d'absence totale sur les lignes droites. |

Resserrements simplifiés : Allemagne/Suisse, 25 m sous R=300 m et 10 m sous
R=100 m ; Autriche, 16,5/11 m ; Danemark, 50 m sous R=2000 m et 25 m sous
R=250 m ; Pologne, 50/25 m. Ces seuils sont des choix de décor lorsque la source
dit seulement de rapprocher les balises. Islande : intervalle divisé par deux
dans les courbes. La vitesse inconnue n'est pas traitée comme une limitation basse.
Les seuils de largeur et les classes ne sont pas des exigences légales déduites.

## France et profils encore provisoires

**France inchangée** : J6 sur 8 % des longues portions principales éligibles,
90 m ; J1/J3/J4 conservées. Ce 8 % traduit la préférence de cet essai, pas une
mesure nationale. Le Cerema ne fournit pas ce pourcentage.

Liechtenstein reprend provisoirement la Suisse. Guernesey, Gibraltar, Île de Man
et Jersey reprennent provisoirement l'emploi local britannique.

AD, AL, AX, BA, BE, BG, BY, CY, EE, FI, FO, GR, HR, HU, LT, LU, LV, MC, MD, ME,
MK, MT, NL, PT, RO, RS, RU, SI, SM, TR, UA, VA, XK, GE, AM et AZ conservent
**le réglage de présence v3 provisoire** : 35 % des longues portions principales,
90 m, plus les balises en virage. Leurs modèles nationaux restent actifs.
Il manque une base suffisamment solide pour certifier leur fréquence respective.
Le mot logiciel `legacy` désigne ce maintien, pas une norme. La référence
finlandaise 27k/2023 a été remplacée en septembre 2024 et n'est pas appliquée
comme une règle actuelle vérifiée.

## Comportement technique et limites

- La phase stable choisit le premier **emplacement**, jamais la présence de toute
  une route dans les nouveaux profils. 50 m donnent 20 balises par côté/km droit.
- Les fragments courts participent sans imposer une balise à chaque morceau de
  quelques mètres. Aux raccords, l'intervalle peut varier : l'origine reste propre
  à chaque identifiant. Cela évite que des voisins chargés dans une autre tuile
  décalent une rangée entière. Ce n'est pas un relevé d'implantation au mètre près.
- Le rayon est estimé sur la géométrie horizontale. La cadence est resserrée dans
  la même rangée ; les anciens substituts J1 ne se superposent pas à cette rangée.
- Le pays est testé à chaque accotement et objet effectif. À géométries complètes
  identiques, les tuiles contiguës se partagent exactement les objets.
- Pas de comptages complets, d'inventaire des balises, de brouillard, de salage
  ni d'éclairage exhaustif. Les bâtons de neige ne sont pas assimilés aux balises.
- Jeton de cache Europe renouvelé ; modèles, trottoirs, ARRÊT/DUR, STOP publics
  et IA conservés. Aucune nouvelle dépendance ni modification de binaire natif.

## Sources

Consultées le 29 octobre 2026. Les éditions anciennes sont signalées ; une
reproduction de manuel est distinguée du site de l'autorité émettrice.

1. **DE-StVO-620** : [StVO, Anlage 4](https://www.gesetze-im-internet.de/stvo_2013/anlage_4.html).
2. **AT-Kaernten-2019** : [manuel de Carinthie, équipement routier](https://strassenbau.ktn.gv.at/DE/repos/files/strassenbau/export156456_inuse/Dateien/PDF/Abt.17/Erhaltung/Erhaltungshandbuch_2019.pdf?exp=818927&fps=7d060e1d7d1385065b21011a4703052fe156604e) ; [AUTO-NOM, 2017, §4.1](https://fti-mobilitaetswende.at/resources/pdf/projektberichte/AUTO-NOM_2017_Teil2_Rahmenbedingungen_Infrastruktur_1101.pdf).
3. **CH-Luzern-653.301** : [directive Leiteinrichtungen](https://vif.lu.ch/-/media/VIF/Dokumente/download/fachordner/Verkehrsmassnahmen/653_Richtlinien_Verkehrsmassnahmen/653_301_Richtlinie_Leiteinrichtungen.pdf).
4. **CZ-BESIP** : [conseils du service ministériel BESIP](https://besip.gov.cz/Clanky/Bezpecne-na-prazdniny-Zpomalte-udrzujte-odstup-a-p).
5. **SK-TP105-2022** : [TP 105, §§4.1 et 6.2](https://www.ssc.sk/files/documents/technicke-predpisy/tp/tp_105_2022.pdf).
6. **DK-N41** : [règlement 2511/2021](https://retsinformation.dk/eli/lta/2021/2511) ; [emploi, 426/2023](https://www.retsinformation.dk/eli/lta/2023/426).
7. **PL-GDDKiA-2022** : [GDDKiA Wrocław, 19 octobre 2022](https://www.gov.pl/web/gddkia-wroclaw/abc-oznakowania-drog---slupki-prowadzace).
8. **ES-OC309 / Bizkaia** : [OC 309/90, document ministériel reproduit](https://studylib.es/doc/6357976/hitos-de-arista---ministerio-de-fomento) ; [projet de Bizkaia, §4.2.1](https://www.bizkaia.eus/home2/Archivos/DPTO10/Temas/Pdf/X0000232-PC-Anejo%2013%20Se%C3%B1alizaci%C3%B3n_Rev1.pdf).
9. **IT-DPR495-art173** : [texte législatif reproduit par l'Université d'Urbino](https://olympus.uniurb.it/index.php?Itemid=137&catid=5&id=15022:dpr49592&option=com_content&view=article).
10. **SE-VGU2015 / NVDB2013** : [VGU 2015:086](https://trafikverket.diva-portal.org/smash/get/diva2%3A1542414/FULLTEXT01.pdf) ; [NVDB TDOK 2013:0381 v9, Kantstolpe](https://www.nvdb.se/globalassets/upload/styrande-och-vagledande-dokument/tdok-2013-0381-regler-for-insamling-och-leverans-ver-9.pdf).
11. **NO-N300-2012** : [N300 partie 2, signe 920, reproduction du manuel de Statens vegvesen](https://www.saferoad-traffic.no/uploads/hb-n300-del2.pdf).
12. **IS-Vegagerdin-2.1** : [Vegagerðin, 2.1 Stikur](https://www.vegagerdin.is/vegagerdin/gagnasafn/leidbeiningar-og-reglur/12194-2/2-1-stikur).
13. **UK-TSM4-15** : [Department for Transport, chapitre 4, 2018, §15](https://assets.publishing.service.gov.uk/media/5c41d683ed915d38b0437c2d/traffic-signs-manual-chapter-4.pdf).
14. **IE-TSM6-6.22** : [TSM chapitre 6, octobre 2025, §§6.22.5–6.22.7](https://www.roadguidelines.ie/wp-content/uploads/2025/11/TSM-Chapter-6-Final-Version-3-October-2025-2025-10-22.pdf).
15. **France** : [Cerema, IISR partie 1, 2023](https://equipementsdelaroute.cerema.fr/IMG/pdf/iisr_1epartie_vc_20230411-mb_cle51d1d3.pdf) ; [circulaire historique J6, 2000](https://dtrf.cerema.fr/pdf/pj/Dtrf/0002/Dtrf-0002409/TO2409.pdf).
16. **Finlande, non appliquée** : [Väylävirasto 27k/2023, remplacée](https://aineistot.vayla.fi/api/file/ava/Julkaisut/Vaylavirasto/vo_2023-27k_reunapaalut_web.pdf).

Les vérifications automatiques concernent le logiciel. L'aspect, l'import et
les performances dans BeamNG.drive sur Windows restent à vérifier en jeu.

## Rumble strip audio

BeamNG.Earth plays a short, soft rumble when the player's car approaches an edge or centerline that is likely to have
longitudinal audio-tactile line marking (ATLM). The setting is **Rumble strip sound** under World settings and is on by
default.

## Where it plays

The current heuristic covers:

- **Australia, New Zealand and the United States**.
- Motorways: the two outside boundaries of each mapped carriageway.
- Rural trunk, primary and secondary roads: outside boundaries, plus the centerline when the carriageway is
  undivided.
- No same-direction lane separators, ramps/links, unpaved roads, or urban non-motorway roads.

The sound triggers as the vehicle approaches a candidate strip, with a short re-arm distance and cooldown so staying
near the line does not produce a continuous loop. This is an audible cue only; it does not apply forces to the vehicle
or change tire, suspension, road collision or handling physics.

## Data limits and rationale

OSM does not provide a reliable global inventory for longitudinal lane-departure rumble strips. The approved
[`traffic_calming=rumble_strip`](https://wiki.openstreetmap.org/wiki/Tag:traffic_calming%3Drumble_strip) describes
transverse strips that span a road, and its documentation says longitudinal lane-departure strips are generally not
mapped. It would be incorrect to treat that tag as a centerline or edge-line installation.

The heuristic is therefore deliberately limited and approximate. NSW guidance says ATLM may be placed on edge, lane and
center lines and targets rural roads based on run-off-road or cross-carriageway risk; Queensland guidance also describes
ATLM as a component of wide-centreline treatments. New Zealand guidance describes strips on state-highway edges and
centrelines. US Federal Highway Administration guidance describes centerline and shoulder/edge strips on rural roads
and notes that agencies decide placement based on road context and design.

References: [NSW Transport for NSW, ATLM installation direction](https://www.transport.nsw.gov.au/sites/default/files/media/documents/rww/projects/01documents/saving-lives-on-country-roads/tetd-2019-01-installation-of-audio-tactile-line-marking.pdf),
[Queensland TMR Technical Note 214](https://www.tmr.qld.gov.au/_/media/busind/techstdpubs/technical-notes/road-safety/tn214.pdf?extension=pdf&hash=5D910408C15A4F5D8DBB9337171ADB54&rev=623814c229dd4564b6b3eff66b2cff45&sc_lang=en&size=5043355),
[NZ Transport Agency, rumble strips](https://nzta.govt.nz/travelling-on-our-roads/safety-cameras/other-safety-infrastructure/rumble-strips),
[FHWA, rumble strip design and construction](https://highways.fhwa.dot.gov/safety/rwd/keep-vehicles-road/rumble-strips/design-construction).

This is a road-class and country heuristic, not a claim that every eligible road has strips or that every treated corridor
is detected. Exact placement would require corridor-level agency inventories or consistent mapped ATLM geometry, neither
of which the project currently has. The country list is kept to regions with the cited public-road guidance and can be
expanded if comparable sources or mapped data become available.
