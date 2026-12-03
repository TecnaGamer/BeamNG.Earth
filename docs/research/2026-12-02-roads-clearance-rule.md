# Roads: the landing rule for low clearance and jutting decks (tq252 item 5), 2026-12-02

Status: written as a design (base 3eb988c33); as built: R1 only (section 5, tq259 r15). Base 3eb988c33 (roads-worse-fix, label ag4). Surface mode only
(BNE_ROADSYS heights / structures / surface); the default mode never runs this code.

## 1. Diagnosis (ag4 tiles, audit dump, aerials)
Tools: roadfix-out/h/diag.py (CS cells), roadfix-out/dbg/near.py (cell -> lower / upper line), tools/ortho_hi.py
(MD 3-inch aerial), `roadsys decks <tiles/.../decks_*.rsdk>` replay with temporary prints (not committed).

### study-railramp (clearance 978 at ag4; default 676)
- Tile g17_37633_49966 is solved: 421 (d) / 618 (ub3) -> 0. The profile-versus-built-ground hole is closed there.
- All 978 cells are in tile g17_37634_49966 (d 255, ub2 677, ub3 985). 809: ground primary fd1c5755 (8.3 m, drive
  flat 5.17-5.36) under the edge of motorway-link deck 4e5aa46b (8.3 m). 108: service 5685dd0c crossing under the same
  deck at 3.91-4.10 m (the 4.0 m service floor: design, counted by the 4.25 m audit). 39: service f03dc797 under
  79391983 at 3.3-4.2 m. 22: three deck ends.
- Plan view of the 809: the two lines run side by side for ~170 m (deck stations 82-222 from its mapped end at
  s 0), centrelines 6-10 m apart, both 8.3 m wide: the paved extents overlap 0-2.3 m, and the deck slab reaches
  ~4.5 m from its line. Cells lie on the lower road's outer 1.1-2.7 m.
- Section: deck top 10.6 m at s 218 (held by the service road's floor) falling in a straight line to 8.7 m at s 82;
  road at 5.2 m; underside 2.0-4.1 m over the lane. Default: deck top 9.6-11.6 m over the same cells (0.9-1.9 m
  higher), so cells only for s < 120.
- net.rs along floors skip the pair by the Seal Beach rule (overlap under half the narrower width = beside, not
  under). Nothing else acts on a "beside" pair: the deck keeps its full width over the lane.
- Aerial (39.2701, -76.6333): the two ramps MERGE on one elevated structure; they are level with each other. The
  map ends fd1c5755's bridge tag ~80 m before the stretch, so we build it on the bare-earth ground 3.5-5.4 m under
  the deck it joins. Real clearance question does not exist there: nothing passes under.
- NOT confirmed: why part.rs caps() (the measured gap between parallel carriageways caps the shoulders) leaves the
  overlap. A replay showed 803 station pairs skipped by `stacked` (a pair with a crossing anywhere along the two
  strokes is exempt for their whole length), but the frame offset of the replay was not resolved, so the pair
  4e5aa46b / fd1c5755 was not identified among them. First step of R4 below.

### study-jfx (clearance 938 at ag4; default 2617: not worse than default)
- 576 cells: service 8c6adbd7 (4 m) running lengthwise under I-83's deck over the last 40-110 m before the deck's
  mapped end; road climbs 4.6 -> 7.4 m (bare-earth ground rising to the abutment), deck top 10.0-10.5 m: 1.0-4.2 m.
  246 cells: ground motorway 03b4c8ab's first 16 m under a deck end (2.3-4.2 m). Rest: ends, 3-50 cells each.
- Aerial (39.2928, -76.6094): the viaduct continues past the mapped bridge end; the service aisle under it is real.
- Same area, from ~/bnge-tests/overnight-1202/GRADE-TRACE.md: streets 27f49975 / 35599346 / aaddca40 cross 5-25 m
  from the deck's end where the default deck is 1.2-2.3 m over them. prof.rs floors them (4.9 m + depth), relaxes
  the floor only past ground - DIG_MAX, and the QP digs the streets 5.0-5.5 m over 25 x 80 m; pins taper over 12 m:
  walls 41-73 %. 104 of jfx's 109 new grade>15 % samples.
- jfx envelope 383 vs ub3 374.75: the deck-end dig taken out in ag2 (measured, checkpoint 13). Not a new cause.

### One class
All of it is the LANDING of a deck: the stretch before a mapped deck end where the deck cannot be a clearance over
today's ground and still meet the ground at its end. A road there is beside the ramp or meets it at grade. Today
the solver treats it as an underpass (floor + dig), or as nothing at all (beside), and the audit counts both.

## 2. The rule set
Landing of deck end E for a lower point P: open(P) = ground(E) + grade_limit(upper) * dist_along_deck(E, P's
station on the upper) - ground(P). The opening the deck can give with no dig, from the map and the plans' ground.

- R1 no dig at a landing (prof.rs, where `lo_floor` takes `ground - DIG_MAX`): the dig credited to a floor is
  DIG_MAX * ramp((open - OPEN_MIN) / (floor - OPEN_MIN)), OPEN_MIN 2.5 m (the audit's opening_blocked height), ramp
  clamped to 0..1. open <= 2.5 m: no dig, the floor relaxes to what the deck reaches (floors_relaxed, as today).
  open >= floor: unchanged. Only for free ends (the support does not run on into another stroke's structure) and
  ground lower roads. Crossing, face and along floors alike. Same weight in the kind-3 dig bound.
- R2 dig walls drivable (roadsys.py pins / earthfast profile_pin_field): a dig pin's taper =
  max(PIN_TAPER_M, |dz| / 0.08).
- R3 deep digs only where mapped: dig over 1.5 m only when the lower road is mapped as a cut (layer < 0,
  cutting, covered / building_passage, tunnel approach); otherwise the floor relaxes. Needs the tags in io.rs segs.
- R4 beside means beside (part.rs caps): the `stacked` exemption becomes local to the crossing (stations within
  face_reach of a crossing of the pair, or within 15 m of an along floor of it). Elsewhere a deck and a ground
  road side by side split the measured gap like any twin: no paved overlap, no deck edge over the lane.
- Not in the rule (needs a design call): raising an unmapped-bridge road (railramp's fd1c5755) to the deck it
  merges with. That is the real picture; it is a fill / implied structure (M3's reverted fills, S3).

## 3. Why general
No place, id or coordinate. Inputs: support intervals, lines, widths, class grade limits, the plans' ground. R1 and
R4 extend two rules the code already has (M2 feasibility relax; M2 "under it, not beside it"). Every mapped bridge
end over a street grid has a landing; GRADE-TRACE expects the same pit at vancouver (buried 819 -> 5266).

## 4. Determinism
IEEE + - * / only; min / max by comparison; no libm, no FMA (no mul_add), no hash maps. ground(E) by at_knots
(linear). Deck ends from st.sup in order; crossings in the existing order. R4's local test iterates net.crossings
in index order into a BTreeMap<(usize, usize), Vec<(f64, f64)>>. R2's taper is one division per pin, rounded as
pins are today.

## 5. Keys
| step | QP_FORMAT | SQ_FORMAT | earthfast / kernels | SWITCH_VERSIONS BNE_ROADSYS | PLANS_FORMAT |
|---|---|---|---|---|---|
| R1 | 9 -> 10 (bounds change) | 4 -> 5 if the square stores the credited dig | 690, HEIGHTS / SURFACE 690 | 9 -> 10 | unchanged |
| R2 | - | - | same build if the taper is native | same bump | unchanged |
| R4 | - | - | SURFACE_KERNEL, same build | same bump | unchanged |
| R3 | 11 | 6 (seg tags) | later | later | unchanged |
One bump for R1 + R2 + R4 together. Native numbers to be re-checked against roads-worse-fix's claims at merge.
As built (tq259 round 15, Codex r259m cut): R1 only, plus the landing's knot bounds (QP_FORMAT 11, Codex r252r P2).
R2 (the dig's own taper, qtaper) is CUT: the nearest segment was chosen before its own taper (r259m P2-1, a 3.125 m
step across 2 cm). The r252r P1 line membership is cut with it (identity members counted a seam packet both squares
emit twice, r259m P2-3); pins_near is the per-run rule and byte dedup again. tq238 F2's face-edge holds are cut too
(r259m P2-2). SQ_FORMAT unchanged at 4; earthfast 694 (697 at the merge with roads-worse-fix), HEIGHTS / SURFACE
694 (PIN_TAPER_KERNEL deleted); BNE_ROADSYS 15 (17 at that merge); BNE_ROADSHAPE (P3b) unchanged (roadshape.py is
dev's file). Squares on disk are keyed by code_key() and the earthfast VERSION in their rssq name.

## 6. Risks
- R1 gives clearance back at real underpasses that sit close to a mapped bridge end (short bridges over a sunken
  street): open is small, the dig was the only way. The ramp keeps part of the dig when open > 2.5 m; expect
  clearance_short to rise at some places while grade / buried / ride fall. Needs the 65-place gate, not 8 places.
- R1 uses the deck's free end; a bridge tag that stops short of the real structure (jfx) makes a landing where the
  real deck is high. The result is today's default picture (deck near the street), not a pit.
- R2 widens digs: more ground under neighbours moves (surface_buried, lips).
- R4 narrows shoulders of decks beside ground roads; where the pair really is stacked away from its crossing
  (a long along run with floors) the 15 m test must keep it exempt. Cause not confirmed (section 1).
- Old and new mixing: one BNE_ROADSYS bump, squares re-keyed by the earthfast VERSION (each QP_FORMAT has its own).

## 7. Tests (fail first)
- prof.rs: a_street_at_a_decks_landing_is_not_dug (street 15 m from a free deck end, ground level: lower stays
  within 0.1 m of ground, floors_relaxed counts it); an_underpass_away_from_the_end_keeps_its_dig (120 m: as today).
- part.rs: a_deck_beside_a_ground_road_splits_the_gap_away_from_their_crossing.
- server/tests/test_roadsys.py: dig pin taper.
- Runs: rerun.sh on the 8 places + railramp + jfx, sumarms vs ag4, then ids65 + gate.py.

## 8. Effort
R1 ~0.5 day with tests, build and the 8 places; R2 ~2 h; R4 ~0.5 day once the cause is confirmed; R3 1-2 days.
The 65-place gate is ~3 h of machine time on top. R1 changes QP bounds, not the solver's structure.
