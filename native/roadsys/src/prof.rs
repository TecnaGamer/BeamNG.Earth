//! G3 PROFILE: one vertical profile per carriageway (stroke), over ground and structure together.
//!
//! Knots every ~5 m along each stroke.
//!
//! Tier A, every stroke on its own: ground knots follow the DEM (weight h), structure / tunnel knots only smoothness
//! (weight 1e-4 h), plus LAMBDA = Ls^4 smoothing of z'' (Ls from the design speed); its ends at a ground junction
//! node held at the node's DEM height (every stroke meeting there reads the same value: joined by construction); a
//! fork branch's or a cut joint's snapped end held at its trunk's Tier A height there (trunks first). Grade and
//! comfort limits as an active set. A pure function of the stroke, the DEM along it and its trunk's Tier A.
//!
//! Tier B, the approach rule (bridgerewrite/DESIGN.md G3; PT3 change 6): a section of a stroke reaches 2 x L_vc(V)
//! past each end of its structure or tunnel, each crossing floor, each deck-level junction and each fork nose or
//! joint inside such a section (L_vc = v^2 g / a_max: the vertical curve that takes the class's grade at the comfort
//! limit). Junction nodes inside a section give the other strokes there a secondary section of the same reach (no
//! further). Sections coupled by crossings, deck-level nodes, noses and joints form a vertical component, solved as
//! one QP; a section's inner ends are held to the Tier A profile (height and slope: two knots), so a component never
//! reaches past its approaches and no tile window ever cuts one. Components are capped at CAP_KM of sections (PT3
//! change 2): couplings are united in a fixed order, one that would pass the cap stays out (recorded), its floor
//! enforced on the upper road against the lower one's Tier A. (A grid bound on components was tried: bounded reads,
//! but one-sided floors at the squares' borders left 9 % of Newark's floors unmet against 1 %: not kept.)
//!
//! Hard limits as an active set (penalties, at most ROUNDS rounds; fixed order): grade (class limit, or the DEM's own
//! local grade + 10 % where steeper), comfort |z''| <= 0.3 m/s^2 / v^2 at the design speed, the crossing floors
//! (clearance + the structure's drawn depth), deck over ground by 1.5 m away from abutments, tunnels 8 m under ground
//! away from portals. A violated limit joins the set; one whose penalty's multiplier turns wrong-signed (the solution
//! held back on its feasible side) leaves it again, at most RELEASES times (M3: penalty rounds alone kept every limit
//! ever met as an equality). Limits still short after the rounds are counted (grade_viol, comfort_viol, floors short)
//! in each square's stats: where they are relaxed. Penalties, not an exact QP: a limit against the couplings or the
//! held section ends stays a little short and is recorded so.
//!
//! M3: a snapped branch's knots past its nose (inside the trunk's surface) lie at the trunk's height (Tier A pins,
//! Tier B couplings); see net.rs for the crossings no longer floored (decks side by side) and the floors' clearance.
//!
//! Solver: the envelope LDL^T and reverse Cuthill-McKee order of native/earthfast/src/structures/heights.rs (the
//! loops copied as they are: fixed order of every sum, IEEE + - * / only, no FMA, no HashMap), on a matrix assembled
//! from triplets sorted by (row, col) with stable order. Output rounded to 1 mm. Every solve is keyed by its whole
//! assembled problem (QP_FORMAT, the matrix, the right-hand side, every constraint): a solution is reused from the
//! process's store only for the very same problem (PT3 change 2's cache: a cold tile does not solve a big
//! component again).
use crate::geom::*;
use crate::net::{Net, SUP_GROUND, SUP_STRUCT, SUP_TUNNEL};
use std::collections::BTreeMap;
use std::sync::{Arc, Mutex, OnceLock};

pub const H_M: f64 = 5.0;
pub const QP_FORMAT: u64 = 20;           // 20: a bridge to its road's very end is on it at the last station (net.rs SUP_END_M), a lower deck measured under another one on its own line lies there (own_under); 19: twin decks measured at two heights are not held together where measurements are missing on one or both (TWIN_OBS_NEAR_M); 18: a tram or bus road's deck that ends down a slope begins at the slope's top (banks.rs, level_banks by class); 17: no road dug under the sea (off_sea, PR 2137); 16: a fork's nose moves towards its node where the trunk's bridge begins just past it (net.rs nose_past, GitHub #514); 15: a junction inside tunnels is not held at the hill over it (bore_node), nor is a tunnel's end or a bridge at its mouth drawn to that (bore_at, chord); 14: the solve goes on to its end where limits it has met stay in it (Qp::finish), decks just off the ground under those that are not, roads that pass at a shallow angle apart (net.rs ground_order, GitHub #866, #1551), a ramp gives way before the road it joins (add_spans, GitHub #1785); 13: a ramp off a deck is above or under the deck its trunk is above or under (net.rs joint_order, GitHub #896); 12: surveys older than the bridge, ends level with a cutting's top (banks.rs), a fork's side from a lane's width (geom.rs branch_side); 2 (M2): split components, feasible floors, measured decks, the chord; 5 (M3): cut zones on the trunk, shallow and along crossings beside a deck; 6 (M5): twin decks coupled, structure runs across strokes; 7: clearances by class and sign, digs to 5 m; 8: the crossing floor held over the crossed face (FACE_*; the constant stayed 7 in 685); 9: the face floors at matching points of the two roads (face_pairs); 10 (tq252 R1): no dig credited at a deck's landing (landing_dig); 11 (tq255, Codex r252r P2): the landing's knot bounds whatever the centre's credit
const ROUNDS: usize = 24;              // (M3: 12 -> 24, the active set's releases)
const RELEASES: u8 = 2;
const RELEASE_MULT: f64 = 1e-2;       // (M3) a multiplier past this, wrong-signed: the limit leaves the active set
const FINISH_ROUNDS: usize = 200;      // (QP 14) Qp::finish: at most this many rounds,
const FINISH_HALVINGS: usize = 40;     // its line search's,
const FINISH_M: f64 = 1e-4;            // and m the largest step below which it is done
const W_PIN: f64 = 1e7;
const W_COUPLE: f64 = 1e9;          // (M2) couplings over every other term: a nose, joint or deck node never parts
const W_FLOOR: f64 = 1e6;
const W_GRADE: f64 = 1e5;
const W_COMFORT: f64 = 1e5;
const W_SIDE: f64 = 1e5;
const NOSE_SHARE: f64 = 0.1;        // of a branch's smoothing and comfort weights where they span its nose (add_spans)
const W_RAMP: f64 = 1e3;            // W_GRADE and W_COMFORT of a ramp solved with the roads it joins (add_spans)
const RAMP_OVER: f64 = 0.04;        // such a ramp's grade past its limit before the full W_GRADE holds it (add_spans)
const W_TWIN: f64 = 1e6;            // (M5) a twin deck's knot to its neighbour's height (per knot)
const TWIN_OBS_DZ_M: f64 = 0.5;     // (M5) m two twins' measured heights may differ before they are not held together
const TWIN_OBS_NEAR_M: f64 = 30.0;  // m along two twins from a pair's own place their measured heights are looked for (past UNDER_OBS_M)
const TWIN_OBS_GAP_M: f64 = 120.0;  // the longest stretch without them between two such places that agree (two bridges over the twins)
const A_MAX: f64 = 0.3;
const DECK_OVER_GROUND: f64 = 1.5;
const TUNNEL_COVER: f64 = 8.0;
const END_FREE_M: f64 = 15.0;
const END_CONT_M: f64 = 1.0;        // (M5) m from a stroke's end a structure's end counts as going on past it
const DECK_DEPTH: f64 = crate::net::DECK_FULL_M;   // net.rs crossings' floor: clearance + this
// (a double deck's upper deck over the lower deck's clearance: today's builder draws it with its full depth too, M2;
// a stacked kit's thinner slab comes with M3)
const STACK_DEPTH: f64 = crate::net::DECK_FULL_M;
const FLOOR_SLACK: f64 = 0.05;
/// (QP 8) a crossing's floor held over the crossed face, not only where the two centrelines cross (DESIGN 3.3: "the
/// floor applies over the crossed face plus 1 m each side"): the upper's profile at the lower's two edges (+ this margin)
/// and the lower's at the upper's two edges. A floor held at one point let the deck fall away from it in a tent over a
/// wide road (a 14 m motorway carriageway: the deck 1.6 m short of its floor at the outer shoulder, tq238)
const FACE_MARGIN_M: f64 = 1.0;
const FACE_SIN_MIN: f64 = 0.25;         // (a shallower crossing's face taken at this angle: the along floors hold the rest)
const FACE_REACH_MAX_M: f64 = 20.0;     // (m from the crossing point at most)

/// (QP 8) The face of a crossing: (du, dl, c): m along the upper stroke from its crossing station us to the lower road's
/// edges (+ FACE_MARGIN_M), m along the lower stroke from ls to the upper's edges, and the signed cosine between the two
/// strokes' directions there (a step t along one is a step t c along the other). Pure: abs / dot / cross / min.
/// (tq259 r15, Codex r259m P2-2: square.rs no longer holds us +- du as chain_heights' holds; the crossings' own
/// stations only. The solve's face floors here are unchanged.)
pub(crate) fn face_reach(net: &Net, up: usize, us: f64, lo: usize, ls: f64) -> (f64, f64, f64) {
    let (tu, tl) = (net.strokes[up].line.at(us).1, net.strokes[lo].line.at(ls).1);
    let sin = { let v = absf(cross(tu, tl)); if v < FACE_SIN_MIN { FACE_SIN_MIN } else { v } };
    let c = dot(tu, tl);
    let cos = absf(c);
    let half = |si: usize, s: f64| -> f64 {
        let mut off = Vec::new();
        net.strokes[si].offsets(s, &mut off);
        if off.is_empty() { 3.5 } else { off[0].max(-off[off.len() - 1]) }
    };
    let (hu, hl) = (half(up, us), half(lo, ls));
    let du = ((hl + hu * cos) / sin + FACE_MARGIN_M).min(FACE_REACH_MAX_M);
    let dl = ((hu + hl * cos) / sin + FACE_MARGIN_M).min(FACE_REACH_MAX_M);
    (du, dl, c)
}

/// (QP 9) The four face floors' stations (upper, lower): the upper's two points du from the crossing with the lower
/// road's point under each (its foot: t along the upper is t c along the lower), and the lower's two points dl from the
/// crossing with the upper's point over each. QP 8 paired every one with the other road's CROSSING station: at a skewed
/// crossing the point under the deck lies up to ~19 m from there along the lower road, so over a graded road the floor
/// was held against the wrong height (too high on its downhill side: a steeper approach; too low uphill: the floor not
/// kept). ru, rl: the stations each road's section allows; a pair cut by either keeps matching points (the step t is cut,
/// both stations move), the last clamp only for rounding. Pure: + - * / and comparisons.
pub(crate) fn face_pairs(us: f64, ls: f64, du: f64, dl: f64, c: f64, ru: (f64, f64), rl: (f64, f64)) -> [(f64, f64); 4] {
    // t: the step along road a (station sa, range ra), t c along road b; cut to both ranges
    let cut = |t: f64, sa: f64, ra: (f64, f64), sb: f64, rb: (f64, f64)| -> f64 {
        let mut t = clampf(t, ra.0 - sa, ra.1 - sa);
        let tb = t * c;
        let tb2 = clampf(tb, rb.0 - sb, rb.1 - sb);
        if tb2 != tb && absf(c) > 1e-9 { t = clampf(tb2 / c, ra.0 - sa, ra.1 - sa); }
        t
    };
    let mut out = [(0.0, 0.0); 4];
    for (k, t) in [-du, du].into_iter().enumerate() {
        let t = cut(t, us, ru, ls, rl);
        out[k] = (clampf(us + t, ru.0, ru.1), clampf(ls + t * c, rl.0, rl.1));
    }
    for (k, t) in [-dl, dl].into_iter().enumerate() {
        let t = cut(t, ls, rl, us, ru);
        out[2 + k] = (clampf(us + t * c, ru.0, ru.1), clampf(ls + t, rl.0, rl.1));
    }
    out
}
const MEASURED_APART_M: f64 = 2.0;
const MEASURED_MIN_CLEAR_M: f64 = 2.0;
/// (QP 12) m of headroom no motor road is built with less of without a sign saying so (14 ft; most countries' legal
/// vehicle height, 4.0 m, and room over it).
const LEAST_CLEAR_M: f64 = 4.3;
/// (QP 12) m a road under a measured deck gives way at most to keep least_floor.
const LEAST_DIG_M: f64 = 1.5;

/// (QP 12) m along a structure from a crossing its measured height is looked for, and the least sine between two roads
/// for one to be over the other whatever their heights say (less: a ramp leaving beside its motorway).
const STALE_NEAR_M: f64 = 15.0;
const STALE_SIN_MIN: f64 = 0.2;

/// (QP 12) m a measured deck stands over its own ground where the survey saw it stand, and the share of its measured
/// stations that has to.
const SEEN_M: f64 = 3.0;
const SEEN_SHARE: f64 = 0.25;

/// The share of the measured stations (ob finite, every h m) of a structure [s0, s1] that stand SEEN_M or more over the
/// ground g there. 0 where none is measured.
fn seen_share(ob: &[f64], g: &[f64], h: f64, s0: f64, s1: f64) -> f64 {
    let (mut n, mut up) = (0usize, 0usize);
    for (i, (o, z)) in ob.iter().zip(g).enumerate() {
        let s = i as f64 * h;
        if s < s0 || s > s1 || !o.is_finite() || !z.is_finite() { continue; }
        n += 1;
        if o - z >= SEEN_M { up += 1; }
    }
    if n == 0 { 0.0 } else { up as f64 / n as f64 }
}

/// (QP 14) m the elevation at a bridge's end may lie under its road there (a portal smeared by the grid); m a
/// measurement may stand over what a road can climb to; what a road climbs at most, over its class's limit.
const END_SMEAR_M: f64 = 3.0;
const OVER_CAP_M: f64 = 0.5;
const CAP_GRADE_OVER: f64 = 0.03;
const LEVEL_OVER_M: f64 = 1.0;     // m a lower deck may be measured over the one on top of it (the two on one surface)
const HIDDEN_GAP_M: f64 = 120.0;    // m of a deck another one hides at most between two measurements of its own
const OWN_LINE_M: f64 = 1.0;        // m such a deck's measurement under the other may lie off the line between those beside it
const OWN_STEP_M: f64 = 0.2;        // m it may step to them over its class's grade (a survey's noise)
const PORTAL_M: f64 = 15.0;         // m between a bridge's end and the tunnel it leads into, at most

/// Whether a tunnel begins within PORTAL_M past station s of a stroke (fwd: onward), on it or on the one after it.
/// ends: per node, the strokes that end there (and whether with their start).
fn bore(net: &Net, ends: &[Vec<(usize, bool)>], si: usize, s: f64, fwd: bool) -> bool {
    let st = &net.strokes[si];
    let is = |si: usize, a: f64, b: f64| net.strokes[si].sup.iter().any(|u| u.kind == SUP_TUNNEL && u.s0 <= b && u.s1 >= a);
    if if fwd { is(si, s, s + PORTAL_M) } else { is(si, s - PORTAL_M, s) } { return true; }
    let left = PORTAL_M - if fwd { st.len() - s } else { s };
    left > 0.0 && ends[if fwd { st.n1 } else { st.n0 }].iter().any(|&(o, start)| (o, start) != (si, !fwd) && {
        let l = net.strokes[o].len();
        if start { is(o, 0.0, left) } else { is(o, l - left, l) }
    })
}

/// (QP 14, #1457) The most a structure of stroke si can stand at at station s where it leads into a tunnel: the ground at
/// that end (a tunnel's road is under it) and the steepest its class climbs from there. Infinity where it leads into none.
fn portal_cap(net: &Net, ends: &[Vec<(usize, bool)>], g: &[Vec<f64>], h: &[f64], si: usize, s: f64) -> f64 {
    let st = &net.strokes[si];
    let mut cap = f64::INFINITY;
    let Some(u) = st.sup.iter().find(|u| u.kind == SUP_STRUCT && s >= u.s0 && s <= u.s1) else { return cap };
    if g[si].is_empty() { return cap; }
    for (e, fwd) in [(u.s0, false), (u.s1, true)] {
        let out = if fwd { (e + LANDING_STEP_M).min(st.len()) } else { (e - LANDING_STEP_M).max(0.0) };
        if (out > e || out < e) && st.support_at(out).kind == SUP_STRUCT { continue; }
        if !bore(net, ends, si, e, fwd) { continue; }
        let z = at_knots(&g[si], h[si], e);
        if z.is_finite() { cap = cap.min(z + END_SMEAR_M + (grade_limit(net, si) + CAP_GRADE_OVER) * absf(e - s)); }
    }
    cap
}

/// Is a lower deck's measured height all[i], under another deck, its own? It is where the deck's clear measurements (ob,
/// none under another deck) lead to it from a side, HIDDEN_GAP_M off at most, knot by knot, no step steeper than the
/// class's grade, nor steeper than that in all; and with clear ones on both sides, no farther from the line
/// between them than OWN_LINE_M. Where the road ends under the other deck (a ramp into another) one side is all there is.
/// Left out with what may be the upper deck's top, two ramps of a large interchange hung up to 1.5 m under their own lidar
/// for 90 m.
fn own_under(ob: &[f64], all: &[f64], i: usize, h: f64, grade: f64) -> bool {
    let v = all[i];
    let most = (HIDDEN_GAP_M / h).ceil() as usize;
    let g = grade + CAP_GRADE_OVER;
    let a = (0..i).rev().take(most).find(|&k| ob[k].is_finite());
    let b = (i + 1..ob.len()).take(most).find(|&k| ob[k].is_finite());
    let steps = |lo: usize, hi: usize| (lo..hi).all(|m| absf(all[m + 1] - all[m]) <= g * h + OWN_STEP_M);     // (false for a NaN)
    match (a, b) {
        (Some(a), Some(b)) => {
            if b - a > most || !(steps(a, i) || steps(i, b)) { return false; }
            let (da, db) = ((i - a) as f64 * h, (b - i) as f64 * h);
            let line = ob[a] + (ob[b] - ob[a]) * (da / (da + db));
            absf(v - ob[a]) <= g * da + OWN_STEP_M && absf(v - ob[b]) <= g * db + OWN_STEP_M && absf(v - line) <= OWN_LINE_M
        }
        // (to the road's end, or near it: no gap of its own past which it could be another's)
        (Some(k), None) => all.len() - 1 - k <= most && steps(k, i) && absf(v - ob[k]) <= g * (i - k) as f64 * h + OWN_STEP_M,
        (None, Some(k)) => k <= most && steps(i, k) && absf(v - ob[k]) <= g * (k - i) as f64 * h + OWN_STEP_M,
        _ => false,
    }
}

/// (QP 14, #1457) A survey from the air sees the topmost thing. A lower deck's line beside or past the deck over it is
/// measured on that deck, on a sign or on a tunnel's portal building, out of reach of the widths the decks over it are
/// looked for by: Pittsburgh's lower deck was held 1 m under the upper one and fell 10 m in its last 20 m to its tunnel.
/// So the height a lower deck can have: under a measured deck, that deck's height less the least floor; at its own end at
/// a tunnel, the ground there (a tunnel's road is under it); from both on at the steepest its class climbs. A run of
/// measurements most of which stand over that is something else's: all of it is left out. Only for structures that pass under another one, or go on from one.
fn drop_tops(net: &Net, h: &[f64], g: &[Vec<f64>], twins: &[(usize, usize, usize, f64)], ob: &mut [Vec<f64>]) {
    let ns = net.strokes.len();
    let grade = |si: usize| grade_limit(net, si) + CAP_GRADE_OVER;
    let mut cap: Vec<Vec<f64>> = (0..ns).map(|si| if ob[si].is_empty() { Vec::new() } else { vec![f64::INFINITY; ob[si].len()] }).collect();
    let knot = |si: usize, s: f64, n: usize| ((s / h[si]).round().max(0.0) as usize).min(n - 1);
    let mut ends: Vec<Vec<(usize, bool)>> = vec![Vec::new(); net.nodes.len()];
    for (si, st) in net.strokes.iter().enumerate() { ends[st.n0].push((si, true)); ends[st.n1].push((si, false)); }
    let mut any = false;
    for c in &net.crossings {
        let (up, us, lo, ls) = if c.upper == c.a { (c.a, c.sa, c.b, c.sb) } else { (c.b, c.sb, c.a, c.sa) };
        if c.along || cap[lo].is_empty() || ob[up].is_empty() { continue; }
        if net.strokes[up].support_at(us).kind != SUP_STRUCT { continue; }
        let Some(u) = net.strokes[lo].sup.iter().find(|u| u.kind == SUP_STRUCT && ls >= u.s0 && ls <= u.s1) else { continue };
        let near = |si: usize, s: f64, reach: f64| -> Option<f64> {
            let at = knot(si, s, ob[si].len());
            (0..=(reach / h[si]).ceil() as usize).flat_map(|d| [at.checked_sub(d), Some(at + d)]).flatten()
                .find_map(|i| ob[si].get(i).copied().filter(|v| v.is_finite()))
        };
        let Some(o) = near(up, us, STALE_NEAR_M) else { continue };
        // (the survey saw the lower one well over the upper one: the map has the two the wrong way round, or the upper
        // is newer than the survey; Pittsburgh's Liberty Bridge, 10 m over the ramp the map puts on top of it)
        if near(lo, ls, MEASURED_NEAR_M).map(|v| v > o + LEVEL_OVER_M).unwrap_or(false) { continue; }
        let n = cap[lo].len();
        let i = knot(lo, ls, n);
        cap[lo][i] = cap[lo][i].min(o - least_floor(net, lo, ls));
        any = true;
        // (its ends at a tunnel)
        for i in 0..n {
            let s = i as f64 * h[lo];
            if s >= u.s0 && s <= u.s1 { cap[lo][i] = cap[lo][i].min(portal_cap(net, &ends, g, h, lo, s)); }
        }
    }
    if !any { return; }
    // along each structure, and on into the ones that go on from it (three rounds: a ramp off a ramp off the deck)
    for e in ends.iter_mut() { e.retain(|&(si, _)| !cap[si].is_empty()); }
    let on = |si: usize, i: usize| net.strokes[si].support_at((i as f64 * h[si]).min(net.strokes[si].len())).kind == SUP_STRUCT;
    for _ in 0..3 {
        for si in 0..ns {
            let n = cap[si].len();
            let step = grade(si) * h[si];
            for i in 1..n { if on(si, i) && on(si, i - 1) { cap[si][i] = cap[si][i].min(cap[si][i - 1] + step); } }
            for i in (1..n).rev() { if on(si, i) && on(si, i - 1) { cap[si][i - 1] = cap[si][i - 1].min(cap[si][i] + step); } }
        }
        for es in &ends {
            let k = |&(si, start): &(usize, bool)| if start { 0 } else { cap[si].len() - 1 };
            let least = es.iter().filter(|e| on(e.0, k(e))).map(|e| cap[e.0][k(e)]).fold(f64::INFINITY, f64::min);
            if !least.is_finite() { continue; }
            let to: Vec<(usize, usize)> = es.iter().map(|e| (e.0, k(e))).filter(|e| on(e.0, e.1)).collect();
            for (si, i) in to { cap[si][i] = least; }
        }
        for si in 0..ns {
            if cap[si].is_empty() { continue; }
            let st = &net.strokes[si];
            for (sn, s) in [(st.snap0, st.cut0), (st.snap1, st.len() - st.cut1)] {
                let Some(sn) = sn else { continue };
                if cap[sn.trunk].is_empty() { continue; }
                let (i, j) = (knot(si, s, cap[si].len()), knot(sn.trunk, sn.s, cap[sn.trunk].len()));
                if !on(si, i) || !on(sn.trunk, j) { continue; }
                let least = cap[si][i].min(cap[sn.trunk][j]);
                cap[si][i] = least;
                cap[sn.trunk][j] = least;
            }
        }
        // (two decks held at one height, twin_pairs: neither above what the other can reach)
        for &(a, ia, b, sb) in twins {
            if cap[a].is_empty() || cap[b].is_empty() { continue; }
            let j = knot(b, sb, cap[b].len());
            let least = cap[a][ia].min(cap[b][j]);
            cap[a][ia] = least;
            cap[b][j] = least;
        }
    }
    for si in 0..ns {
        let n = cap[si].len();
        let mut i = 0;
        while i < n {
            if !ob[si][i].is_finite() { i += 1; continue; }
            // (one surface goes on over a gap where another deck hides it, as far as its class's grade joins the two)
            let i0 = i;
            let mut n1 = 0usize;
            let mut over = 0usize;
            loop {
                while i < n && ob[si][i].is_finite() {
                    n1 += 1;
                    if ob[si][i] > cap[si][i] + OVER_CAP_M { over += 1; }
                    i += 1;
                }
                let gap = (HIDDEN_GAP_M / h[si]).ceil() as usize;
                let Some(k) = (i..n.min(i + gap)).find(|&k| ob[si][k].is_finite()) else { break };
                if absf(ob[si][k] - ob[si][i - 1]) > grade_limit(net, si) * (k + 1 - i) as f64 * h[si] { break; }
                i = k;
            }
            if 2 * over > n1 {
                if std::env::var("ROADSYS_DEBUG_FLOORS").is_ok() {
                    eprintln!("tops {:x} [{:.0} {:.0}]: {} of {} over, {:.2} against {:.2}", net.strokes[si].uid, i0 as f64 * h[si], (i - 1) as f64 * h[si], over, n1, ob[si][i0], cap[si][i0]);
                }
                for v in &mut ob[si][i0..i] { *v = f64::NAN; }
            }
        }
    }
}

/// (QP 12) The least a measured deck's road stands over the road under it: its sign's or class's clearance, at most
/// LEAST_CLEAR_M, over the thinnest structure drawn (fitdepth::MIN_M).
fn least_floor(net: &Net, lo: usize, s: f64) -> f64 {
    crate::net::clearance_at(net, lo, s).min(LEAST_CLEAR_M) + crate::fitdepth::MIN_M + crate::net::LEVEL_MARGIN_M
}

const RAIL_UNDER_M: f64 = 0.5;      // (M5) m a railway line's ground lies under the deck's own ground at least to be under it  // (M5) m a measured deck stands over the road under it at least for its floor to hold
const MEASURED_NEAR_M: f64 = 60.0;  // (M3) m from a floor its decks' measurements are looked for  // (M3) m two measured decks may lie closer than a floor before it is left out
const DIG_MAX: f64 = 5.0;          // (M5: 2 -> 5 m, the user 2026-11-24: where the floor needs more than the comfort limits allow the deck to lift, the road under is cut, the one solve weighing both by class)
// (QP 17) A road is not dug under the sea: the sea's water tiles flood their whole square (server/seatiles.py), so a street
// dug under a bridge on low ground by the sea lay under water (Bal Harbour's streets under the Haulover bridge, 0.7-1 m
// up, dug to -0.6 and -1.0 m). Today's grading keeps the same rule and numbers (grading.UNDER_SEA_M, UNDER_POLDER_M).
const SEA_KEEP: f64 = 0.5;         // m over the sea (heights are above it) a dig's floor stays
const SEA_POLDER: f64 = -1.0;      // m: ground this far under the sea is behind dikes (the water tiles split off it): dug as before
const SEA_NEAR: usize = 4;         // knots to each side whose ground a smoothed road may come down to by the sea
const SEA_ROUGH: f64 = 0.3;        // m under its own ground it may at most
const SEA_MOUTH_M: f64 = 150.0;    // m before a tunnel's mouth a road's way down is no dig under a bridge: not held off the sea
const OPEN_MIN: f64 = 2.5;         // (QP 10, R1) m a deck's landing opens over the road's ground at most for no dig to be credited (the audit's opening_blocked height)
const LANDING_STEP_M: f64 = 0.5;   // (QP 10) m past a structure interval's end its stroke is looked at for another structure going on
const OBS_W: f64 = 50.0;
const W_CHORD: f64 = 0.05;          // a deck knot's pull toward its approaches' chord (per m: a ground knot's 1)
const CHORD_OUT_M: f64 = 10.0;
const UNDER_OBS_M: f64 = 25.0;
const UNDER_FILL_M: f64 = 4.0;      // m past a structure's half width its crossed road's ground is lined across
const UNDER_FILL_DZ: f64 = 0.3;     // m a ground point stands over that line to be taken for the structure      // m round a stroke's crossing under a structure its measurements are left out             // a measured deck knot's weight (per m: a ground knot's)           // m a ground road may dip under its ground (an underpass's cut)      // m a relaxed floor keeps under what the grades reach
pub const CAP_KM: f64 = 40.0;
const STORE_MAX: usize = 4096;

#[derive(Clone, Debug, Default)]
pub struct ProfStats {
    pub components: usize,
    pub tier_a: usize,
    pub tier_b: usize,
    pub sections: usize,
    pub secondary: usize,
    pub knots: usize,
    pub biggest_component_knots: usize,
    pub biggest_component_km: f64,
    pub cap_cuts: usize,
    pub rounds_max: usize,
    pub factor_fail: usize,
    pub crossings: usize,
    pub floors_met: usize,
    pub floor_short_max_m: f64,
    pub floors_relaxed: usize,          // floors the grade limits cannot reach from the sections' held ends
    pub floors_measured_out: usize,     // (M3) floors left out: both decks measured there, closer than the floor
    pub stale: usize,                   // (QP 12) structures whose survey is older than the bridge
    pub floors_measured: usize,         // (M5) floors at the clearance a measured deck keeps over the road under it
    pub floor_faces: usize,             // (QP 8) face floors (a crossing's floor at the crossed face's edges, FACE_*)
    pub floor_faces_met: usize,
    pub floor_relax_max_m: f64,
    pub stacked: usize,                 // floors of a double deck (the lower deck's clearance + STACK_DEPTH)
    pub grade_viol: usize,
    pub comfort_viol: usize,
    pub couple_max_mm: f64,
    pub solves: usize,
    pub reused: usize,
}

pub struct Profiles {
    pub h: Vec<f64>,
    pub z: Vec<Vec<f64>>,
    pub comp_of: Vec<usize>,          // stroke -> the component of its first section (usize::MAX: Tier A only)
    pub comp_cpu: Vec<f64>,
    pub keys: Vec<u64>,               // stroke -> the key of its profile (its Tier A, mixed with its components')
    pub sections: Vec<Vec<(f64, f64, usize)>>,   // stroke -> (s0, s1, component)
    pub stats: ProfStats,
    pub g: Vec<Vec<f64>>,             // (diagnostics) stroke -> the ground at its knots
    pub ob: Vec<Vec<f64>>,            // (diagnostics) stroke -> the measured deck heights at its knots (NaN: none)
    pub stale: Vec<(usize, f64, f64)>, // (QP 12) (stroke, s0, s1) of the structures whose survey is older than they are
    pub tier_a: Vec<Vec<f64>>,        // (diagnostics) stroke -> its Tier A profile
}

impl Profiles {
    pub fn at(&self, si: usize, s: f64) -> f64 {
        let z = &self.z[si];
        if z.is_empty() { return 0.0; }
        if z.len() == 1 { return z[0]; }
        let h = self.h[si];
        let f = s / h;
        let mx = (z.len() - 1) as f64;
        let f = clampf(f, 0.0, mx);
        let i = (f as usize).min(z.len() - 2);
        let u = f - i as f64;
        z[i] * (1.0 - u) + z[i + 1] * u
    }
}

/// A linear form: sum of (var, coef) terms.
#[derive(Clone)]
struct Lin { t: [(usize, f64); 4], n: usize }

impl Lin {
    fn val(&self, z: &[f64]) -> f64 { let mut v = 0.0; for k in 0..self.n { v += self.t[k].1 * z[self.t[k].0]; } v }
}

/// An inequality lo <= form (or form <= hi), with weight.
struct Ineq { f: Lin, bound: f64, ge: bool, w: f64, kind: u8, orig: f64 }

fn lin_at(base: usize, nk: usize, h: f64, s: f64, sign: f64, t: &mut Vec<(usize, f64)>) {
    let f = clampf(s / h, 0.0, (nk - 1) as f64);
    let i = (f as usize).min(nk.saturating_sub(2));
    let u = f - i as f64;
    if nk == 1 { t.push((base, sign)); return; }
    t.push((base + i, sign * (1.0 - u)));
    t.push((base + i + 1, sign * u));
}

fn mklin(t: &[(usize, f64)]) -> Lin {
    let mut l = Lin { t: [(0, 0.0); 4], n: t.len().min(4) };
    for k in 0..l.n { l.t[k] = t[k]; }
    l
}

/// heights.rs rcm (copied).
fn rcm(adj: &[Vec<usize>]) -> Vec<usize> {
    let n = adj.len();
    let mut seen = vec![false; n];
    let mut order = Vec::with_capacity(n);
    let mut by: Vec<usize> = (0..n).collect();
    by.sort_by_key(|&i| (adj[i].len(), i));
    for &s in &by {
        if seen[s] { continue; }
        seen[s] = true;
        let mut q = std::collections::VecDeque::new();
        q.push_back(s);
        while let Some(v) = q.pop_front() {
            order.push(v);
            let mut nb: Vec<usize> = adj[v].iter().copied().filter(|&w| !seen[w]).collect();
            nb.sort_by_key(|&w| (adj[w].len(), w));
            for w in nb { if !seen[w] { seen[w] = true; q.push_back(w); } }
        }
    }
    order.reverse();
    order
}

/// heights.rs ldl_solve's loops on envelope rows, one after another in rows: row i, at start[i], holds columns
/// first[i]..=i. Every sum runs in column order.
fn ldl(first: &[usize], start: &[usize], rows: &mut [f64], mut y: Vec<f64>) -> Option<Vec<f64>> {
    let n = y.len();
    let mut d = vec![0.0f64; n];
    let mut ld = vec![0.0f64; n];       // (row i's entries by their column's d, from column first[i] on)
    for i in 0..n {
        let fi = first[i];
        let (done, rest) = rows.split_at_mut(start[i]);
        let ri = &mut rest[..=i - fi];
        for j in fi..i {
            let fj = first[j];
            let k0 = fi.max(fj).min(j);
            let rj = &done[start[j] + k0 - fj..start[j] + j - fj];
            let mut acc = ri[j - fi];
            for (a, b) in ld[k0 - fi..j - fi].iter().zip(rj) { acc -= a * b; }
            let l = acc / d[j];
            ri[j - fi] = l;
            ld[j - fi] = l * d[j];
        }
        let mut acc = ri[i - fi];
        for (l, dk) in ri[..i - fi].iter().zip(&d[fi..i]) { acc -= l * l * dk; }
        if !(acc > 0.0) || !acc.is_finite() { return None; }
        d[i] = acc;
    }
    for i in 0..n {
        let fi = first[i];
        let mut acc = y[i];
        for (l, yk) in rows[start[i]..start[i] + i - fi].iter().zip(&y[fi..i]) { acc -= l * yk; }
        y[i] = acc;
    }
    for i in 0..n { y[i] /= d[i]; }
    for i in (0..n).rev() {
        let fi = first[i];
        let yi = y[i];
        for (l, yk) in rows[start[i]..start[i] + i - fi].iter().zip(&mut y[fi..i]) { *yk -= l * yi; }
    }
    if y.iter().all(|v| v.is_finite()) { Some(y) } else { None }
}

/// The normal equations of a problem's objective in factor order pos, kept for its rounds: each adds its own limits to
/// a copy (an entry's terms summed in the order given, the objective's first).
struct Sym<'a> { pos: &'a [usize], first: Vec<usize>, start: Vec<usize>, rows: Vec<f64>, rhs: &'a [f64] }

/// Where each envelope row starts, and their length together.
fn row_starts(first: &[usize]) -> (Vec<usize>, usize) {
    let mut at = 0;
    let start = first.iter().enumerate().map(|(i, &f)| { let a = at; at += i - f + 1; a }).collect();
    (start, at)
}

impl<'a> Sym<'a> {
    /// trip: (i, j, v) for every (i, j) and (j, i) term pair of the objective.
    fn new(pos: &'a [usize], trip: &[(usize, usize, f64)], rhs: &'a [f64]) -> Sym<'a> {
        let mut first: Vec<usize> = (0..pos.len()).collect();
        for &(i, j, _) in trip {
            let (r, c) = (pos[i], pos[j]);
            if c < first[r] { first[r] = c; }
        }
        let (start, len) = row_starts(&first);
        let mut rows = vec![0.0; len];
        for &(i, j, v) in trip {
            let (r, c) = (pos[i], pos[j]);
            if r >= c { rows[start[r] + c - first[r]] += v; }
        }
        Sym { pos, first, start, rows, rhs }
    }

    /// The solution with w (form - bound)^2 of every limit in held added.
    fn solve<'b>(&self, held: impl Iterator<Item = &'b Ineq> + Clone) -> Option<Vec<f64>> {
        let (n, pos) = (self.pos.len(), self.pos);
        let mut first = self.first.clone();
        for c in held.clone() {
            let t = &c.f.t[..c.f.n];
            let lo = t.iter().map(|x| pos[x.0]).min().unwrap_or(0);
            for x in t { let r = pos[x.0]; if lo < first[r] { first[r] = lo; } }
        }
        let (start, len) = row_starts(&first);
        let mut rows = vec![0.0; len];
        for i in 0..n {
            let k = i - self.first[i] + 1;
            let end = start[i] + i - first[i] + 1;
            rows[end - k..end].copy_from_slice(&self.rows[self.start[i]..self.start[i] + k]);
        }
        let mut b = vec![0.0; n];
        for i in 0..n { b[pos[i]] = self.rhs[i]; }
        for c in held {
            let t = &c.f.t[..c.f.n];
            for &(ia, ca) in t {
                let r = pos[ia];
                b[r] += c.w * ca * c.bound;
                for &(ib, cb) in t {
                    let k = pos[ib];
                    if r >= k { rows[start[r] + k - first[r]] += c.w * ca * cb; }
                }
            }
        }
        let y = ldl(&first, &start, &mut rows, b)?;
        Some(pos.iter().map(|&p| y[p]).collect())
    }
}

/// Add w (form - r)^2 to the normal equations.
fn add_sq(trip: &mut Vec<(usize, usize, f64)>, rhs: &mut [f64], f: &Lin, r: f64, w: f64) {
    for a in 0..f.n {
        let (ia, ca) = f.t[a];
        rhs[ia] += w * ca * r;
        for b in 0..f.n {
            let (ib, cb) = f.t[b];
            trip.push((ia, ib, w * ca * cb));
        }
    }
}

fn grade_limit(net: &Net, si: usize) -> f64 {
    let st = &net.strokes[si];
    let link = st.parts.iter().any(|p| net.segs[net.edges[p.edge].seg].link);
    if st.cls == 1 && !link { 0.05 } else if st.cls == 2 && !link { 0.06 } else if link { 0.07 } else { 0.10 }
}

/// The cost of moving a stroke, by class (motorway 10, trunk 6, primary and ramps 2, the rest 1).
fn class_weight(net: &Net, si: usize) -> f64 {
    let st = &net.strokes[si];
    let link = st.parts.iter().any(|p| net.segs[net.edges[p.edge].seg].link);
    if link { 2.0 } else { match st.cls { 1 => 10.0, 2 => 6.0, 3 => 2.0, _ => 1.0 } }
}

/// The approach reach of a stroke: 2 x the vertical curve that takes its class's grade at the comfort limit.
pub fn reach_m(net: &Net, si: usize) -> f64 {
    let v = (net.strokes[si].kmh / 3.6).max(5.0);
    2.0 * clampf(v * v * grade_limit(net, si) / A_MAX, 30.0, 400.0)
}

// ------------------------------------------------------------------------------------------- the solve store

/// Solutions by the key of their whole problem (process-wide, bounded; a hit is the same problem's own answer).
fn store() -> &'static Mutex<(BTreeMap<u64, Arc<Vec<f64>>>, std::collections::VecDeque<u64>)> {
    static S: OnceLock<Mutex<(BTreeMap<u64, Arc<Vec<f64>>>, std::collections::VecDeque<u64>)>> = OnceLock::new();
    S.get_or_init(|| Mutex::new((BTreeMap::new(), std::collections::VecDeque::new())))
}

pub fn store_clear() {
    let mut s = store().lock().unwrap();
    s.0.clear();
    s.1.clear();
}

struct Hasher(u64);
impl Hasher {
    fn new() -> Hasher { Hasher(0xcbf29ce484222325 ^ QP_FORMAT.wrapping_mul(0x9e3779b97f4a7c15)) }
    fn u64(&mut self, v: u64) { for b in v.to_le_bytes() { self.0 ^= b as u64; self.0 = self.0.wrapping_mul(0x100000001b3); } }
    fn f64(&mut self, v: f64) { self.u64(v.to_bits()); }
}

/// A problem: n variables, the objective's triplets and right-hand side, the inequalities, an initial guess.
struct Qp { n: usize, trip: Vec<(usize, usize, f64)>, rhs: Vec<f64>, cons: Vec<Ineq>, guess: Vec<f64> }

impl Qp {
    fn key(&self) -> u64 {
        let mut h = Hasher::new();
        h.u64(self.n as u64);
        for &(i, j, v) in &self.trip { h.u64(i as u64); h.u64(j as u64); h.f64(v); }
        for &v in &self.rhs { h.f64(v); }
        for c in &self.cons {
            h.u64(c.f.n as u64);
            for k in 0..c.f.n { h.u64(c.f.t[k].0 as u64); h.f64(c.f.t[k].1); }
            h.f64(c.bound); h.u64(c.ge as u64); h.f64(c.w); h.u64(c.kind as u64);
        }
        for &v in &self.guess { h.f64(v); }
        h.0
    }

    /// The active-set solve (or the store's answer for this very problem), rounded to 1 mm.
    fn solve(&self, stats: &mut ProfStats) -> (Vec<f64>, u64) {
        let key = self.key();
        if let Some(v) = store().lock().unwrap().0.get(&key).cloned() {
            stats.reused += 1;
            return ((*v).clone(), key);
        }
        stats.solves += 1;
        let n = self.n;
        let mut adj: Vec<Vec<usize>> = vec![Vec::new(); n];
        for &(i, j, _) in &self.trip { if i != j { adj[i].push(j); } }
        for c in &self.cons { for a in 0..c.f.n { for b2 in 0..c.f.n { if a != b2 { adj[c.f.t[a].0].push(c.f.t[b2].0); } } } }
        for a in adj.iter_mut() { a.sort(); a.dedup(); }
        let order = rcm(&adj);
        let mut pos = vec![0usize; n];
        for (k, &v) in order.iter().enumerate() { pos[v] = k; }
        let sym = Sym::new(&pos, &self.trip, &self.rhs);
        let mut active = vec![false; self.cons.len()];
        let mut released = vec![0u8; self.cons.len()];
        let mut zz = self.guess.clone();
        let mut rounds = 0;
        for _r in 0..ROUNDS {
            rounds += 1;
            match sym.solve(self.cons.iter().zip(&active).filter(|x| *x.1).map(|x| x.0)) {
                Some(v) => zz = v,
                None => { stats.factor_fail += 1; break; }
            }
            // (M3) an exact active set: a violated limit joins it; one in it that the solution leaves on its feasible
            // side (its penalty pulls toward the bound: a wrong-signed multiplier) leaves it, at most RELEASES times (no
            // cycling). Penalty rounds alone kept every limit ever met as an equality: curves held at the comfort bound
            // where nothing asked for them.
            let mut changed = 0;
            for (k, c) in self.cons.iter().enumerate() {
                let v = c.f.val(&zz);
                if active[k] {
                    // (its multiplier as the penalty gives it, 2 w (bound - value) for a lower bound: negative, the
                    // penalty holds the solution back from where it would go: the limit does not bind)
                    let slack = if c.ge { v - c.bound } else { c.bound - v };
                    if 2.0 * c.w * slack > RELEASE_MULT && released[k] < RELEASES { active[k] = false; released[k] += 1; changed += 1; }
                    continue;
                }
                let bad = if c.ge { v < c.bound - 1e-3 } else { v > c.bound + 1e-3 };
                if bad { active[k] = true; changed += 1; }
            }
            if changed == 0 { break; }
        }
        // (a limit in the set that does not bind, or, the rounds spent, one short outside it)
        let unfinished = self.cons.iter().enumerate().any(|(k, c)| {
            let v = c.f.val(&zz);
            let slack = if c.ge { v - c.bound } else { c.bound - v };
            if active[k] { 2.0 * c.w * slack > RELEASE_MULT } else { slack < -1e-3 }
        });
        if unfinished { rounds += self.finish(&sym, &mut zz, stats); }
        if rounds > stats.rounds_max { stats.rounds_max = rounds; }
        for v in zz.iter_mut() { *v = (*v * 1000.0).round() / 1000.0; }
        let mut s = store().lock().unwrap();
        if !s.0.contains_key(&key) {
            s.0.insert(key, Arc::new(zz.clone()));
            s.1.push_back(key);
            while s.1.len() > STORE_MAX { if let Some(k) = s.1.pop_front() { s.0.remove(&k); } }
        }
        (zz, key)
    }

    /// (QP 14) The solve where the rounds above end with limits in the active set that no longer bind, each released
    /// RELEASES times and met again: held as equalities they pulled a street under five motorway decks 5 m up to them
    /// (#866), and stood in 52 of the 654 problems of that interchange. The same penalty objective (every limit short of
    /// its bound costs w short^2) is convex and piecewise quadratic: from zz, each round goes to the solution of the
    /// limits short there, as far as the objective falls on the way (Newton with an exact line search: no limit can
    /// cycle), until that set is the solution's own. Returns the rounds.
    fn finish(&self, sym: &Sym, zz: &mut Vec<f64>, stats: &mut ProfStats) -> usize {
        let short = |c: &Ineq, v: f64| if c.ge { c.bound - v } else { v - c.bound };
        for r in 0..FINISH_ROUNDS {
            let held: Vec<&Ineq> = self.cons.iter().filter(|c| short(c, c.f.val(zz)) > 0.0).collect();
            let Some(to) = sym.solve(held.iter().copied()) else { stats.factor_fail += 1; return r; };
            let d: Vec<f64> = to.iter().zip(zz.iter()).map(|(a, b)| a - b).collect();
            // half the objective's slope along d at zz + t d: a + t b from the terms, and each limit's own
            let (mut a, mut b) = (0.0, 0.0);
            for &(i, j, v) in &self.trip { a += v * d[i] * zz[j]; b += v * d[i] * d[j]; }
            for i in 0..self.n { a -= self.rhs[i] * d[i]; }
            let along: Vec<(f64, f64, f64)> = self.cons.iter().map(|c| (short(c, c.f.val(zz)), if c.ge { -c.f.val(&d) } else { c.f.val(&d) }, c.w))
                .filter(|x| x.1 != 0.0).collect();
            let slope = |t: f64| {
                let mut v = a + t * b;
                for &(s0, ds, w) in &along { let s = s0 + t * ds; if s > 0.0 { v += w * s * ds; } }
                v
            };
            let mut t = 1.0;
            if slope(1.0) > 0.0 {
                let (mut lo, mut hi) = (0.0, 1.0);
                for _ in 0..FINISH_HALVINGS { t = 0.5 * (lo + hi); if slope(t) > 0.0 { hi = t; } else { lo = t; } }
                t = hi;
            }
            // (done by the whole step, not by the part taken: a limit met at once cuts that to nothing far from the end)
            let mut most = 0.0f64;
            for i in 0..self.n { zz[i] += t * d[i]; most = most.max(absf(d[i])); }
            if most < FINISH_M { return r + 1; }
        }
        FINISH_ROUNDS
    }

    fn check(&self, z: &[f64], stats: &mut ProfStats) {
        for c in &self.cons {
            let v = c.f.val(z);
            let short = if c.ge { c.bound - v } else { v - c.bound };
            match c.kind {
                1 => if short > 0.005 * H_M { stats.grade_viol += 1; },
                2 => if short > 0.5 * absf(c.bound) + 0.002 { stats.comfort_viol += 1; },
                4 => {
                    // (against the true floor: a relaxed one is counted apart, floors_relaxed)
                    let short = if c.orig.is_nan() { short } else { c.orig - v };
                    stats.crossings += 1;
                    if short <= 0.05 { stats.floors_met += 1; }
                    if short > stats.floor_short_max_m { stats.floor_short_max_m = short; }
                }
                5 => {
                    let short = if c.orig.is_nan() { short } else { c.orig - v };
                    stats.floor_faces += 1;
                    if short <= 0.05 { stats.floor_faces_met += 1; }
                }
                _ => {}
            }
        }
    }
}

/// One stroke's knot range [i0, i1] in a problem, its variables from `base`.
#[derive(Clone, Copy)]
struct Span { si: usize, i0: usize, i1: usize, base: usize }

/// The ground's chord under a structure interval at station s: linear between the ground at its two ends.
fn chord(st: &crate::net::Stroke, sup: crate::net::Sup, h: f64, gs: &[f64], s: f64, cont: (bool, bool)) -> Option<f64> {
    let m = gs.len();
    let at = |x: f64| -> f64 { let f = clampf(x / h, 0.0, (m - 1) as f64); let i = (f as usize).min(m.saturating_sub(2)); let u = f - i as f64;
                               if m < 2 { gs[0] } else { gs[i] * (1.0 - u) + gs[i + 1] * u } };
    let (a, b) = (sup.s0.max(0.0), sup.s1.min(st.len()));
    // (M5: an end where the structure goes on past the stroke's end (another stroke's deck there, a nose on a deck) has
    // no approach ground: the chord is the other end's level; both such: none. The ground under the next deck pulled
    // a viaduct's joint down toward the valley floor)
    let (ca, cb) = (cont.0 && a <= END_CONT_M, cont.1 && b >= st.len() - END_CONT_M);
    // (anchored on the approach ground CHORD_OUT_M outside each end: the DEM at a structure end is often the ground
    // below already, where the map's range was lengthened over a road under it)
    // (QP 15: not into a tunnel: there the elevation has the hill over it, the mouth is at the end itself,
    // read at the first knot outside: between two knots the elevation still has part of the hill)
    let out = |e: f64, x: f64| if st.support_at(x).kind != SUP_TUNNEL { at(x) } else if x < e { at((e / h).ceil() * h) } else { at((e / h).floor() * h) };
    let (za, zb) = (out(a, (a - CHORD_OUT_M).max(0.0)), out(b, (b + CHORD_OUT_M).min(st.len())));
    match (ca, cb) {
        (true, true) => return None,
        (true, false) => return Some(zb),
        (false, true) => return Some(za),
        _ => {}
    }
    if b - a <= 1e-6 { return Some(za); }
    Some(za + (zb - za) * clampf((s - a) / (b - a), 0.0, 1.0))
}

/// (QP 12) Past each structure's end that lies on the side of what it crosses (banks.rs), the ground samples gs (h m
/// apart along st) up to the slope's top are set to the top's height.
fn level_banks(st: &crate::net::Stroke, h: f64, gs: &mut [f64]) {
    let grade = crate::banks::grade_of(&st.cls_s);
    // (one station more: the first lies up to h past the end, and top takes fewer than look_of holds for the line's end)
    let look = crate::banks::look_of(grade) + if grade < crate::banks::GRADE { h } else { 0.0 };
    let kind = |i: i64| st.support_at((i as f64 * h).min(st.len())).kind;
    for u in st.sup.iter().filter(|u| u.kind == SUP_STRUCT) {
        for (e, dir) in [(u.s0, -1i64), (u.s1, 1i64)] {
            // the ground stations past this end, up to the next structure and one onto it (its abutment stands on the
            // slope's top where two bridges are a slope apart)
            let mut i = if dir > 0 { (e / h).floor() as i64 + 1 } else { (e / h).ceil() as i64 - 1 };
            let mut run: Vec<usize> = Vec::new();
            let mut ends = false;
            while i >= 0 && i < gs.len() as i64 && absf(i as f64 * h - e) <= look && !ends {
                ends = kind(i) == SUP_STRUCT && !run.is_empty();
                if kind(i) != SUP_GROUND && !ends { break; }
                run.push(i as usize);
                i += dir;
            }
            let z: Vec<f64> = run.iter().map(|&i| gs[i]).collect();
            let Some(top) = crate::banks::top(&z, h, ends, grade) else { continue };
            for &i in &run[..top] { gs[i] = z[top]; }
        }
    }
}

/// (M5) Per stroke, whether a structure goes on past each of its ends: another stroke's structure ends at that node
/// (a deck-level node), or the end is snapped (a nose / joint) to a trunk on a structure there.
pub fn struct_cont(net: &Net) -> Vec<(bool, bool)> {
    let mut ends: Vec<Vec<(usize, bool)>> = vec![Vec::new(); net.nodes.len()];
    for (si, st) in net.strokes.iter().enumerate() { ends[st.n0].push((si, true)); ends[st.n1].push((si, false)); }
    let end_struct = |si: usize, start: bool| { let st = &net.strokes[si]; st.support_at(if start { 0.0 } else { st.len() }).kind == SUP_STRUCT };
    net.strokes.iter().enumerate().map(|(si, st)| {
        let one = |start: bool| -> bool {
            let node = if start { st.n0 } else { st.n1 };
            if ends[node].iter().any(|&(o, a)| (o, a) != (si, start) && end_struct(o, a)) { return true; }
            match if start { st.snap0 } else { st.snap1 } {
                Some(sn) => net.strokes[sn.trunk].support_at(sn.s).kind == SUP_STRUCT,
                None => false,
            }
        };
        (one(true), one(false))
    }).collect()
}

/// (QP 10, R1) The share of DIG_MAX a floor may take from the road under it by the opening the deck can give there with
/// no dig (open, m) and the floor (m): 0 up to OPEN_MIN, 1 from the floor on, linear between. A floor at or under
/// OPEN_MIN: 1 once the opening passes OPEN_MIN. Pure: - / and comparisons.
fn landing_ramp(open: f64, floor: f64) -> f64 {
    if !(open > OPEN_MIN) { return 0.0; }
    if !(floor > OPEN_MIN) || open >= floor { return 1.0; }
    clampf((open - OPEN_MIN) / (floor - OPEN_MIN), 0.0, 1.0)
}

/// (QP 10, R1, tq252) The dig (m) a floor of the upper stroke at station us over the lower at ls may take from the lower
/// road: DIG_MAX x landing_ramp(open, floor), open = the least over the upper's structure's FREE ends E (the structure
/// does not go on past it into another stroke's or another structure) of ground(E) + the upper's grade limit x the
/// distance along it from E, less the lower's ground: the most the deck can stand over the lower road's ground and
/// still meet the ground at its mapped end. Near a free end (the deck's LANDING) a road there meets the ramp at grade or
/// runs beside it, it is no underpass: the road is not dug for the floor (jfx: a 5 m pit over 25 x 80 m); the deck and
/// its approach take it, or it relaxes where the grades cannot reach it (floors_relaxed).
/// Returns (the dig, the landing's top: the least ground(E) + grade x distance; diagnostics only: the floor still relaxes
/// only past what the grades reach from the section's held ends, ach_hi). (DIG_MAX, infinity) where
/// the upper is not on a structure there, the lower is not on the ground, or no end is free. Pure: + - * / and
/// comparisons; ground linear at the knots.
/// (QP 10, R1) The lower road's ground knots i0..=i1 under the deck's face (within face_reach's dl of the crossing at
/// ls) at a landing, each with its least height: its ground less the dig landing_dig credits at its own point (the
/// upper's station over it); a knot credited the whole DIG_MAX is left to add_spans' own bound. Whatever the centre's
/// credit (QP 11, Codex r252r P2: QP 10 bounded the knots only when the centre's was short, so a face knot in the
/// landing beside a fully credited centre kept the generic 5 m the face floor did not credit). Pure: as landing_dig.
fn landing_knot_bounds(net: &Net, g: &[Vec<f64>], h: &[f64], cont: &[(bool, bool)], up: usize, us: f64, lo: usize, ls: f64,
                       floor: f64, i0: usize, i1: usize) -> Vec<(usize, f64)> {
    let mut out = Vec::new();
    let (_du, dl, c) = face_reach(net, up, us, lo, ls);
    for i in i0..=i1 {
        let s = (i as f64 * h[lo]).min(net.strokes[lo].len());
        if absf(s - ls) > dl || net.strokes[lo].support_at(s).kind != SUP_GROUND { continue; }
        let (d, _) = landing_dig(net, g, h, cont, up, us + (s - ls) * c, lo, s, floor);
        if !(d < DIG_MAX) { continue; }
        out.push((i, g[lo][i] - d));
    }
    out
}

fn landing_dig(net: &Net, g: &[Vec<f64>], h: &[f64], cont: &[(bool, bool)], up: usize, us: f64, lo: usize, ls: f64, floor: f64) -> (f64, f64) {
    let st = &net.strokes[up];
    let sup = st.support_at(us);
    if sup.kind != SUP_STRUCT || net.strokes[lo].support_at(ls).kind != SUP_GROUND || g[up].is_empty() || g[lo].is_empty() { return (DIG_MAX, f64::INFINITY); }
    let len = st.len();
    let gl = grade_limit(net, up);
    let (a, b) = (sup.s0.max(0.0), sup.s1.min(len));
    // (free: not where the structure goes on past the stroke's end, nor into another structure interval of its own)
    let fa = !(cont[up].0 && a <= END_CONT_M) && !(a > LANDING_STEP_M && st.support_at(a - LANDING_STEP_M).kind == SUP_STRUCT);
    let fb = !(cont[up].1 && b >= len - END_CONT_M) && !(b < len - LANDING_STEP_M && st.support_at(b + LANDING_STEP_M).kind == SUP_STRUCT);
    let mut top = f64::INFINITY;
    if fa { let v = at_knots(&g[up], h[up], a) + gl * (us - a).max(0.0); if v < top { top = v; } }
    if fb { let v = at_knots(&g[up], h[up], b) + gl * (b - us).max(0.0); if v < top { top = v; } }
    if !top.is_finite() { return (DIG_MAX, f64::INFINITY); }
    (DIG_MAX * landing_ramp(top - at_knots(&g[lo], h[lo], ls), floor), top)
}

/// The support at station s; on the last END_CONT_M of a stroke the tunnel that reaches it (a mapped range may stop a rounding
/// short, and one knot of open road there held the whole tube up at the hill's surface).
fn bore_at(st: &crate::net::Stroke, s: f64) -> crate::net::Sup {
    let own = st.support_at(s);
    if own.kind != SUP_GROUND || st.len() <= 2.0 * END_CONT_M || (s >= END_CONT_M && s <= st.len() - END_CONT_M) { return own; }
    let near = st.support_at(if s < END_CONT_M { END_CONT_M } else { st.len() - END_CONT_M });
    if near.kind == SUP_TUNNEL { near } else { own }
}

/// (QP 17) The least height low (its ground less the dig) of a ground road whose ground is g, held off the sea: SEA_KEEP over
/// it on ground above that, the ground itself on lower ground, low as it is behind dikes (g at or under SEA_POLDER) or
/// where g is not a number. Pure: comparisons.
fn off_sea(g: f64, low: f64) -> f64 {
    let hold = if g >= SEA_KEEP { SEA_KEEP } else if g > SEA_POLDER { g } else { return low; };
    if hold > low { hold } else { low }
}

/// (QP 17) off_sea for ground knot i of a road, bridge or not: on low ground the hold is the lowest ground within SEA_NEAR
/// knots, at most SEA_ROUGH under the knot's own. Held at each knot's own ground the solve could not smooth a bump: a
/// road with no bridge near it rode on the peaks of the elevation data, 0.1-0.25 m up. Pure: comparisons.
fn off_sea_smooth(gs: &[f64], i: usize, low: f64) -> f64 {
    let g = gs[i];
    if !(g > SEA_POLDER) { return low; }
    let mut hold = g;
    for &v in &gs[i.saturating_sub(SEA_NEAR)..(i + SEA_NEAR + 1).min(gs.len())] {
        if v > SEA_POLDER && v < hold { hold = v; }
    }
    if g - SEA_ROUGH > hold { hold = g - SEA_ROUGH; }
    if hold > SEA_KEEP { hold = SEA_KEEP; }
    if hold > low { hold } else { low }
}

/// (QP 17) Whether station s of a stroke lies within SEA_MOUTH_M of one of its tunnels: a harbour tunnel's ramp goes under
/// the sea by design, and held at SEA_KEEP to its mouth the tube began that much higher and steeper.
fn to_mouth(st: &crate::net::Stroke, s: f64) -> bool {
    st.sup.iter().any(|u| u.kind == SUP_TUNNEL && s >= u.s0 - SEA_MOUTH_M && s <= u.s1 + SEA_MOUTH_M)
}

/// The objective and limits of stroke spans: DEM following, smoothing, grade, comfort, deck over ground, tunnel cover.
/// tied: the strokes of one component, solved together, where a ramp gives way before the road it joins does. Its grade and
/// comfort limits weigh W_RAMP, so it gets some 2 % steeper than its limit before the other road's ground is left (RAMP_OVER at the most); and
/// past its nose its knots are its trunk's surface (cut_knots), so the trunk's own smoothing, grade and comfort hold
/// there, not the ramp's as well (across the nose they count NOSE_SHARE). In full they lifted Chicago's Kennedy
/// Expressway by 1.5 m to meet a ramp whose bridge ends 40 m before its nose (GitHub #1785).
fn add_spans(net: &Net, spans: &[Span], h: &[f64], g: &[Vec<f64>], ob: &[Vec<f64>], cont: &[(bool, bool)], tied: bool, qp: &mut Qp) {
    for sp in spans {
        let st = &net.strokes[sp.si];
        let (hh, gs) = (h[sp.si], &g[sp.si]);
        let gl = grade_limit(net, sp.si);
        let v = (st.kmh / 3.6).max(5.0);
        let kappa = A_MAX / (v * v);
        let ls = clampf(0.4 * st.kmh, 15.0, 60.0);
        let lam = ls * ls * ls * ls;
        let m = gs.len();
        let var = |i: usize| sp.base + (i - sp.i0);
        // (M2: the whole stroke's objective by its class, so its own shape (Tier A) is the same and moving it within a
        // component costs this much more: freeways stay down and the cross street rises, design G3)
        let cw = class_weight(net, sp.si);
        for i in sp.i0..=sp.i1 {
            let s = (i as f64 * hh).min(st.len());
            let sup = bore_at(st, s);
            let w = cw * if sup.kind == SUP_GROUND { hh } else { 1e-4 * hh };
            qp.trip.push((var(i), var(i), w));
            qp.rhs[var(i)] += w * gs[i];
            // (M2: a deck knot pulled lightly toward the chord between its approaches' grounds: on a long deck with
            // nothing measured the curvature alone carried the approach ramps on into a 4-5 m hump, Seal Beach)
            if sup.kind == SUP_STRUCT {
                if let Some(c) = chord(st, sup, hh, gs, s, cont[sp.si]) {
                    qp.trip.push((var(i), var(i), cw * W_CHORD * hh));
                    qp.rhs[var(i)] += cw * W_CHORD * hh * c;
                }
            }
            // (M2: a measured deck height, a soft target with a ground knot's weight)
            if sup.kind == SUP_STRUCT {
                if let Some(&o) = ob[sp.si].get(i) { if o.is_finite() { qp.trip.push((var(i), var(i), cw * OBS_W * hh)); qp.rhs[var(i)] += cw * OBS_W * hh * o; } }
            }
            // (M2: a ground road dips at most DIG_MAX under its ground: a floor out of reach is relaxed, not dug)
            if sup.kind == SUP_GROUND {
                qp.cons.push(Ineq { f: mklin(&[(var(i), 1.0)]), bound: if to_mouth(st, s) { gs[i] - DIG_MAX } else { off_sea_smooth(gs, i, gs[i] - DIG_MAX) }, ge: true, w: W_SIDE, kind: 3, orig: f64::NAN });
            }
            // (M5: an end the structure goes on past is no abutment: deck over ground holds up to it)
            let (ca, cb) = (cont[sp.si].0 && sup.s0 <= END_CONT_M, cont[sp.si].1 && sup.s1 >= st.len() - END_CONT_M);
            let far = (ca || s > sup.s0 + END_FREE_M) && (cb || s < sup.s1 - END_FREE_M);
            // (M2: only where the ground lies under the chord between the structure's two end grounds by more than
            // the clearance: a surface model holding the bridge itself, Copernicus' DSM, lifted every deck over it)
            if sup.kind == SUP_STRUCT && far && chord(st, sup, hh, gs, s, cont[sp.si]).map(|c| gs[i] + DECK_OVER_GROUND < c).unwrap_or(false) {
                qp.cons.push(Ineq { f: mklin(&[(var(i), 1.0)]), bound: gs[i] + DECK_OVER_GROUND, ge: true, w: W_SIDE, kind: 3, orig: f64::NAN });
            }
            if sup.kind == SUP_TUNNEL && far {
                qp.cons.push(Ineq { f: mklin(&[(var(i), 1.0)]), bound: gs[i] - TUNNEL_COVER, ge: false, w: W_SIDE, kind: 3, orig: f64::NAN });
            }
        }
        let mut on = vec![false; m];
        if tied {
            for (start, sn) in [(true, st.snap0), (false, st.snap1)] {
                let Some(sn) = sn else { continue };
                for (i, _) in cut_knots(net, sp.si, start, &sn, hh, m, h[sn.trunk]) { on[i] = true; }
            }
        }
        let ramp = tied && !st.parts.is_empty() && st.parts.iter().all(|p| net.segs[net.edges[p.edge].seg].link);
        let (w_grade, w_comfort) = if ramp { (W_RAMP, W_RAMP) } else { (W_GRADE, W_COMFORT) };
        let share = |i: usize| -> f64 {
            match on[i - 1] as u8 + on[i] as u8 + on[i + 1] as u8 { 0 => 1.0, 3 => 0.0, _ => NOSE_SHARE }
        };
        for i in (sp.i0 + 1)..sp.i1 {
            if share(i) == 0.0 { continue; }
            let c = cw * lam / (hh * hh * hh) * share(i);
            let f = mklin(&[(var(i - 1), 1.0), (var(i), -2.0), (var(i + 1), 1.0)]);
            add_sq(&mut qp.trip, &mut qp.rhs, &f, 0.0, c);
        }
        let measured = |i: usize| -> bool { ob[sp.si].get(i).map(|v| v.is_finite()).unwrap_or(false) };
        for i in sp.i0..sp.i1 {
            if on[i] && on[i + 1] { continue; }
            if measured(i) && measured(i + 1) { continue; }     // (M2: a measured deck's own grade)
            // the DEM's own grade over +-4 knots where steeper than the class limit (+10 %)
            let (a, b) = (i.saturating_sub(4), (i + 5).min(m - 1));
            let dg = absf(gs[b] - gs[a]) / (((b - a) as f64) * hh).max(1e-6);
            let sup = st.support_at(i as f64 * hh);
            let lim = if sup.kind == SUP_GROUND && dg * 1.1 > gl { dg * 1.1 } else { gl };
            let f = mklin(&[(var(i + 1), 1.0), (var(i), -1.0)]);
            qp.cons.push(Ineq { f: f.clone(), bound: lim * hh, ge: false, w: w_grade, kind: 1, orig: f64::NAN });
            qp.cons.push(Ineq { f, bound: -lim * hh, ge: true, w: w_grade, kind: 1, orig: f64::NAN });
            if ramp {
                let f = mklin(&[(var(i + 1), 1.0), (var(i), -1.0)]);
                qp.cons.push(Ineq { f: f.clone(), bound: (lim + RAMP_OVER) * hh, ge: false, w: W_GRADE, kind: 1, orig: f64::NAN });
                qp.cons.push(Ineq { f, bound: -(lim + RAMP_OVER) * hh, ge: true, w: W_GRADE, kind: 1, orig: f64::NAN });
            }
        }
        for i in (sp.i0 + 1)..sp.i1 {
            if measured(i - 1) && measured(i) && measured(i + 1) { continue; }   // (M2: a measured deck's own curves)
            let f = mklin(&[(var(i - 1), 1.0), (var(i), -2.0), (var(i + 1), 1.0)]);
            if share(i) == 0.0 { continue; }
            let b = kappa * hh * hh;
            qp.cons.push(Ineq { f: f.clone(), bound: b, ge: false, w: w_comfort * share(i), kind: 2, orig: f64::NAN });
            qp.cons.push(Ineq { f, bound: -b, ge: true, w: w_comfort * share(i), kind: 2, orig: f64::NAN });
        }
    }
}

/// Union-find with the smaller root kept.
fn find(p: &mut [usize], x: usize) -> usize { let mut r = x; while p[r] != r { r = p[r]; } let mut y = x; while p[y] != r { let n = p[y]; p[y] = r; y = n; } r }

/// Every stroke's knot points (for the ground heights: g_of gets them in stroke order, then the nodes' points).
pub fn knot_points(net: &Net, need: Option<&[bool]>) -> (Vec<f64>, Vec<usize>, Vec<P2>) {
    let ns = net.strokes.len();
    let mut h = vec![H_M; ns];
    let mut nk = vec![0usize; ns];
    let mut pts = Vec::new();
    for si in 0..ns {
        let len = net.strokes[si].len();
        let m = ((len / H_M).ceil() as usize).max(1) + 1;
        nk[si] = m;
        h[si] = if m > 1 { len / (m - 1) as f64 } else { len.max(1.0) };
        if need.map(|v| v[si]).unwrap_or(true) {
            for i in 0..m { pts.push(net.strokes[si].line.at((i as f64 * h[si]).min(len)).0); }
        }
    }
    for n in &net.nodes { pts.push(n.p); }
    (h, nk, pts)
}

/// The profiles of the strokes `need` marks (all when None; Profiles of the others stay empty), ground heights from
/// g_of (the points of knot_points, in its order).
/// A Tier B section: knots [i0, i1] of stroke si (stations s0..s1); secondary: a junction neighbour's.
pub struct Sec { pub si: usize, pub i0: usize, pub i1: usize, pub s0: f64, pub s1: f64, pub secondary: bool }

/// A coupling of two sections: 0 a crossing floor (net.crossings[idx]), 1 a node (nodes[idx]), 2 a nose or joint
/// (stroke idx / 2, at its start when idx is odd); key: its fixed order.
#[derive(Clone)]
pub struct Cpl { pub key: (u8, u64, u64, i64, i64), pub a: usize, pub b: usize, pub what: u8, pub idx: usize }

/// The sections, couplings and components of the strokes `need` marks (topology and geometry only: no heights).
pub struct Plan {
    pub h: Vec<f64>,
    pub nk: Vec<usize>,
    pub secs: Vec<Sec>,
    pub sec_of: Vec<Vec<usize>>,
    pub cpl: Vec<Cpl>,
    pub joined: Vec<bool>,
    pub root: Vec<usize>,
    pub full_root: Vec<usize>,      // section -> its component before any split (reads take all of it)
    pub ends: Vec<Vec<(usize, bool)>>,
    pub deck_node: Vec<bool>,
    pub cap_cuts: usize,
    pub twins: Vec<(usize, usize, usize, f64)>,     // (M5) (stroke, knot, beside stroke, its station): twin decks
}

impl Plan {
    pub fn sec_at(&self, si: usize, s: f64) -> Option<usize> {
        self.sec_of[si].iter().copied().find(|&k| s >= self.secs[k].s0 - 1e-6 && s <= self.secs[k].s1 + 1e-6)
    }
}

/// The split of every full component over CAP_KM (bridgerewrite/DESIGN.md G3, M2): a data-only rule on the component
/// itself. Unbreakable couplings (noses, joints, deck-level nodes) are contracted first; a part over the cap is ordered
/// breadth-first from its smallest section along its couplings (neighbours in index order) and cut where the fewest
/// breakable couplings cross between the prefix and the rest, each side at least a fifth of the part (else a
/// twentieth; ties: the more even split, then the shorter prefix); the cut couplings stay out (a cut floor is held
/// against the lower road's Tier A, a cut node at the node's own ground). Again on every resulting part until all fit
/// or a part is one unbreakable group (kept whole, recorded). Returns (joined per coupling, couplings cut).
fn split_components(secs: &[Sec], cpl: &[Cpl], full_root: &[usize], unbreakable: &[bool]) -> (Vec<bool>, usize) {
    let nsec = secs.len();
    let mut joined = vec![true; cpl.len()];
    let mut cuts = 0usize;
    let km: Vec<f64> = secs.iter().map(|x| (x.s1 - x.s0) / 1000.0).collect();
    let mut groups: BTreeMap<usize, Vec<usize>> = BTreeMap::new();
    for i in 0..nsec { groups.entry(full_root[i]).or_default().push(i); }
    let mut of_group: BTreeMap<usize, Vec<usize>> = BTreeMap::new();     // root -> couplings
    for (k, c) in cpl.iter().enumerate() { of_group.entry(full_root[c.a]).or_default().push(k); }
    for (root, mem) in &groups {
        let total: f64 = mem.iter().map(|&i| km[i]).sum();
        if total <= CAP_KM { continue; }
        let ks = of_group.get(root).cloned().unwrap_or_default();
        // super-nodes: sections joined by unbreakable couplings
        let mut sp: Vec<usize> = (0..nsec).collect();
        for &k in &ks {
            if !unbreakable[k] { continue; }
            let (ra, rb) = (find(&mut sp, cpl[k].a), find(&mut sp, cpl[k].b));
            if ra != rb { let (lo, hi) = if ra < rb { (ra, rb) } else { (rb, ra) }; sp[hi] = lo; }
        }
        let sup_of: BTreeMap<usize, usize> = mem.iter().map(|&i| (i, find(&mut sp, i))).collect();
        let mut sup_km: BTreeMap<usize, f64> = BTreeMap::new();
        for &i in mem { *sup_km.entry(sup_of[&i]).or_insert(0.0) += km[i]; }
        let mut work: Vec<Vec<usize>> = vec![sup_km.keys().copied().collect()];
        while let Some(part) = work.pop() {
            let pkm: f64 = part.iter().map(|v| sup_km[v]).sum();
            if pkm <= CAP_KM || part.len() < 2 { continue; }
            let inpart: std::collections::BTreeSet<usize> = part.iter().copied().collect();
            // breakable couplings still joined inside the part, as super-node edges
            let mut adj: BTreeMap<usize, Vec<(usize, usize)>> = BTreeMap::new();
            for &k in &ks {
                if unbreakable[k] || !joined[k] { continue; }
                let (a, b) = (sup_of[&cpl[k].a], sup_of[&cpl[k].b]);
                if a == b || !inpart.contains(&a) || !inpart.contains(&b) { continue; }
                adj.entry(a).or_default().push((b, k));
                adj.entry(b).or_default().push((a, k));
            }
            for v in adj.values_mut() { v.sort(); }
            // breadth-first order from the smallest super-node (then the smallest unvisited)
            let mut order: Vec<usize> = Vec::with_capacity(part.len());
            let mut seen: std::collections::BTreeSet<usize> = std::collections::BTreeSet::new();
            for &s0 in &part {
                if seen.contains(&s0) { continue; }
                seen.insert(s0);
                let mut q = std::collections::VecDeque::new();
                q.push_back(s0);
                while let Some(v) = q.pop_front() {
                    order.push(v);
                    if let Some(nb) = adj.get(&v) { for &(w, _) in nb { if seen.insert(w) { q.push_back(w); } } }
                }
            }
            let pos: BTreeMap<usize, usize> = order.iter().enumerate().map(|(i, &v)| (v, i)).collect();
            // sweep: cut count between order[..t] and the rest
            let mut best: Option<(usize, i64, usize)> = None;      // (cut count, imbalance mm, t)
            for pass in 0..2 {
                let min_side = if pass == 0 { 0.2 } else { 0.05 } * pkm;
                let mut cut = 0i64;
                let mut acc = 0.0;
                for t in 1..order.len() {
                    let v = order[t - 1];
                    acc += sup_km[&v];
                    if let Some(nb) = adj.get(&v) { for &(w, _) in nb { if pos[&w] < t - 1 { cut -= 1; } else { cut += 1; } } }
                    if acc < min_side || pkm - acc < min_side { continue; }
                    let cand = (cut.max(0) as usize, ((2.0 * acc - pkm).abs() * 1e6).round() as i64, t);
                    if best.map(|b| cand < b).unwrap_or(true) { best = Some(cand); }
                }
                if best.is_some() { break; }
            }
            let Some((_, _, t)) = best else { continue };
            for (v, nb) in &adj {
                if pos[v] >= t { continue; }
                for &(w, k) in nb { if pos[&w] >= t && joined[k] { joined[k] = false; cuts += 1; } }
            }
            // the parts left: connected through what stays joined
            let mut pp: BTreeMap<usize, usize> = part.iter().map(|&v| (v, v)).collect();
            fn f2(p: &mut BTreeMap<usize, usize>, x: usize) -> usize { let mut r = x; while p[&r] != r { r = p[&r]; } r }
            for (v, nb) in &adj {
                for &(w, k) in nb {
                    if !joined[k] { continue; }
                    let (ra, rb) = (f2(&mut pp, *v), f2(&mut pp, w));
                    if ra != rb { let (lo, hi) = if ra < rb { (ra, rb) } else { (rb, ra) }; pp.insert(hi, lo); }
                }
            }
            let mut sub: BTreeMap<usize, Vec<usize>> = BTreeMap::new();
            for &v in &part { let r = f2(&mut pp, v); sub.entry(r).or_default().push(v); }
            if sub.len() < 2 { continue; }
            for (_r, p) in sub.into_iter().rev() { work.push(p); }
        }
    }
    (joined, cuts)
}

/// (M5) m between two decks' carriageways (their outer boundaries) at most for them to be twins (deck.rs TWIN_M)
pub const TWIN_GAP_M: f64 = 3.0;
const TWIN_COS: f64 = 0.9063077870366499;       // cos 25 deg
const TWIN_CELL_M: f64 = 16.0;
const TWIN_HALF_MAX_M: f64 = 20.0;

fn half_at(st: &crate::net::Stroke, s: f64, offs: &mut Vec<f64>) -> f64 {
    st.offsets(s, offs);
    if offs.is_empty() { 3.5 } else { offs[0].max(-offs[offs.len() - 1]).min(TWIN_HALF_MAX_M) }
}

/// (M5) The twin pairs of the strokes want marks: (stroke a, knot i, stroke b, station on b) for every structure knot
/// of a beside a structure of b (uid a < uid b) at the same map level, near parallel (25 deg), apart by at most their
/// half widths + TWIN_GAP_M. Fixed order: strokes by index, knots in order,
/// candidates by stroke index.
pub fn twin_pairs(net: &Net, h: &[f64], nk: &[usize], want: &dyn Fn(usize) -> bool) -> Vec<(usize, usize, usize, f64)> {
    let ns = net.strokes.len();
    // (T1, Opts.tunnels: twin tunnels too: two carriageways' tubes side by side, each floor solved alone under the
    // streets' floors over them, came 2 m apart, each tube's walls through the other's lanes: Moscow's Garden Ring)
    let twin = |k: u8| k == SUP_STRUCT || (net.opts.tunnels && k == SUP_TUNNEL);
    let mut offs = Vec::new();
    let mut grid: BTreeMap<(i64, i64), Vec<usize>> = BTreeMap::new();
    let mut has: Vec<bool> = vec![false; ns];
    for si in 0..ns {
        if !want(si) || nk[si] == 0 { continue; }
        let st = &net.strokes[si];
        if !st.sup.iter().any(|u| twin(u.kind)) { continue; }
        has[si] = true;
        for i in 0..nk[si] {
            let s = (i as f64 * h[si]).min(st.len());
            if !twin(st.support_at(s).kind) { continue; }
            let p = st.line.at(s).0;
            let key = ((p[0] / TWIN_CELL_M).floor() as i64, (p[1] / TWIN_CELL_M).floor() as i64);
            let v = grid.entry(key).or_default();
            if v.last() != Some(&si) { v.push(si); }
        }
    }
    let mut out = Vec::new();
    let reach = TWIN_HALF_MAX_M * 2.0 + TWIN_GAP_M;
    let r = (reach / TWIN_CELL_M).ceil() as i64;
    let mut cand: Vec<usize> = Vec::new();
    for a in 0..ns {
        if !has[a] { continue; }
        let st = &net.strokes[a];
        for i in 0..nk[a] {
            let s = (i as f64 * h[a]).min(st.len());
            let ka = st.support_at(s).kind;
            if !twin(ka) { continue; }
            let (p, t) = st.line.at(s);
            let (cx, cy) = ((p[0] / TWIN_CELL_M).floor() as i64, (p[1] / TWIN_CELL_M).floor() as i64);
            cand.clear();
            for dx in -r..=r { for dy in -r..=r {
                if let Some(v) = grid.get(&(cx + dx, cy + dy)) { for &b in v { if b != a && net.strokes[b].uid > st.uid { cand.push(b); } } }
            } }
            cand.sort_unstable();
            cand.dedup();
            let ha = half_at(st, s, &mut offs);
            for &b in &cand {
                let sb_ = &net.strokes[b];
                let (sb, off) = sb_.line.project(p, 0.0, sb_.len());
                let ub = sb_.support_at(sb);
                if ub.kind != ka { continue; }
                let tb = sb_.line.at(sb).1;
                if absf(dot(t, tb)) < TWIN_COS { continue; }
                let hb = half_at(sb_, sb, &mut offs);
                let d = absf(off);
                // (at one map level only: decks at two levels side by side or one over the other are a double deck or
                // ramps parting in height (Fort Pitt's: held together, one fell 13 m into a V); at one level a ramp's
                // deck merging into its road's is one surface)
                if d > ha + hb + TWIN_GAP_M || ub.level != st.support_at(s).level { continue; }
                out.push((a, i, b, sb));
            }
        }
    }
    out
}

pub fn plan(net: &Net, need: Option<&[bool]>) -> Plan { plan_w(net, need, None) }

/// plan() with the sections cut to a window (heights' squares, square.rs): each section keeps its runs of knots inside
/// the box (min x, min y, max x, max y); a cut end is an inner end (held to Tier A, height and slope) and a coupling
/// outside the window holds nothing.
pub fn plan_w(net: &Net, need: Option<&[bool]>, window: Option<[f64; 4]>) -> Plan {
    let ns = net.strokes.len();
    let want = |si: usize| need.map(|v| v[si]).unwrap_or(true);
    let (h, nk, _pts) = knot_points(net, Some(&vec![false; ns]));
    let mut ends: Vec<Vec<(usize, bool)>> = vec![Vec::new(); net.nodes.len()];
    for (si, st) in net.strokes.iter().enumerate() {
        ends[st.n0].push((si, true));
        ends[st.n1].push((si, false));
    }
    let end_sup = |si: usize, start: bool| { let st = &net.strokes[si]; st.support_at(if start { 0.0 } else { st.len() }).kind };
    let deck_node: Vec<bool> = (0..net.nodes.len()).map(|n| ends[n].len() >= 2 && ends[n].iter().any(|&(si, a)| end_sup(si, a) == SUP_STRUCT)).collect();
    let snap_station = |si: usize, start: bool| -> f64 { let st = &net.strokes[si]; if start { st.cut0 } else { st.len() - st.cut1 } };
    let mut cap_cuts = 0usize;
    // ---- Tier B sections (the approach rule)
    let reach: Vec<f64> = (0..ns).map(|si| reach_m(net, si)).collect();
    let mut prim: Vec<Vec<(f64, f64)>> = vec![Vec::new(); ns];
    for (si, st) in net.strokes.iter().enumerate() {
        if !want(si) { continue; }
        for u in &st.sup { if u.kind != SUP_GROUND { prim[si].push((u.s0 - reach[si], u.s1 + reach[si])); } }
    }
    for c in &net.crossings {
        if want(c.a) { prim[c.a].push((c.sa - reach[c.a], c.sa + reach[c.a])); }
        if want(c.b) { prim[c.b].push((c.sb - reach[c.b], c.sb + reach[c.b])); }
    }
    for n in 0..net.nodes.len() {
        if !deck_node[n] { continue; }
        for &(si, a) in &ends[n] {
            if !want(si) { continue; }
            let len = net.strokes[si].len();
            prim[si].push(if a { (-1.0, reach[si]) } else { (len - reach[si], len + 1.0) });
        }
    }
    let merge = |v: &mut Vec<(f64, f64)>, len: f64| {
        for x in v.iter_mut() { x.0 = x.0.max(0.0); x.1 = x.1.min(len); }
        v.retain(|x| x.1 - x.0 > 1e-6);
        v.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap());
        let mut out: Vec<(f64, f64)> = Vec::new();
        for x in v.drain(..) {
            if let Some(l) = out.last_mut() { if x.0 <= l.1 + 2.0 * H_M { if x.1 > l.1 { l.1 = x.1; } continue; } }
            out.push(x);
        }
        *v = out;
    };
    let inside = |v: &[(f64, f64)], s: f64| v.iter().any(|x| s >= x.0 - 1e-6 && s <= x.1 + 1e-6);
    for si in 0..ns { let len = net.strokes[si].len(); merge(&mut prim[si], len); }
    // noses and joints inside a trunk's section reach into the snapped stroke (twice: chains of joints)
    for _ in 0..3 {
        let mut add: Vec<(usize, (f64, f64))> = Vec::new();
        for (si, st) in net.strokes.iter().enumerate() {
            if !want(si) { continue; }
            for (start, sn) in [(true, st.snap0), (false, st.snap1)] {
                let Some(sn) = sn else { continue };
                if !want(sn.trunk) { continue; }
                let s = snap_station(si, start);
                if inside(&prim[sn.trunk], sn.s) && !inside(&prim[si], s) {
                    // (from the stroke's own end: the branch has no inner end at its nose, nothing pins it there)
                    add.push((si, if start { (-1.0, s + reach[si]) } else { (s - reach[si], net.strokes[si].len() + 1.0) }));
                }
                if inside(&prim[si], s) && !inside(&prim[sn.trunk], sn.s) {
                    add.push((sn.trunk, (sn.s - reach[sn.trunk], sn.s + reach[sn.trunk])));
                }
            }
        }
        if add.is_empty() { break; }
        for (si, x) in add { prim[si].push(x); }
        for si in 0..ns { let len = net.strokes[si].len(); merge(&mut prim[si], len); }
    }
    // secondary sections: a ground junction node at a primary section's end gives the node's other strokes one
    let mut sec: Vec<Vec<(f64, f64)>> = vec![Vec::new(); ns];
    for n in 0..net.nodes.len() {
        if deck_node[n] || ends[n].len() < 2 { continue; }
        let touched = ends[n].iter().any(|&(si, a)| want(si) && inside(&prim[si], if a { 0.0 } else { net.strokes[si].len() }));
        if !touched { continue; }
        for &(si, a) in &ends[n] {
            if !want(si) { continue; }
            let len = net.strokes[si].len();
            let e = if a { 0.0 } else { len };
            if inside(&prim[si], e) { continue; }
            sec[si].push(if a { (-1.0, reach[si]) } else { (len - reach[si], len + 1.0) });
        }
    }
    // (M2) a nose or joint inside a trunk's secondary section reaches into the snapped stroke too, and one inside the
    // branch's reaches into its trunk: no nose left with one side solved and the other at Tier A (0.36 m, Newark)
    {
        let mut add: Vec<(usize, (f64, f64))> = Vec::new();
        for (si, st) in net.strokes.iter().enumerate() {
            if !want(si) { continue; }
            for (start, sn) in [(true, st.snap0), (false, st.snap1)] {
                let Some(sn) = sn else { continue };
                if !want(sn.trunk) { continue; }
                let s = snap_station(si, start);
                let tr = inside(&prim[sn.trunk], sn.s) || inside(&sec[sn.trunk], sn.s);
                let br = inside(&prim[si], s) || inside(&sec[si], s);
                if tr && !br {
                    add.push((si, if start { (-1.0, s + reach[si]) } else { (s - reach[si], net.strokes[si].len() + 1.0) }));
                }
                if br && !tr { add.push((sn.trunk, (sn.s - reach[sn.trunk], sn.s + reach[sn.trunk]))); }
            }
        }
        for (si, x) in add { sec[si].push(x); }
    }
    // sections as knot ranges; ids in stroke order
    let mut secs: Vec<Sec> = Vec::new();
    let mut sec_of: Vec<Vec<usize>> = vec![Vec::new(); ns];
    for si in 0..ns {
        if !want(si) { continue; }
        let len = net.strokes[si].len();
        let mut all: Vec<(f64, f64, bool)> = prim[si].iter().map(|x| (x.0, x.1, false)).collect();
        let mut sv = sec[si].clone();
        merge(&mut sv, len);
        for x in sv { if !all.iter().any(|y| x.0 < y.1 && x.1 > y.0) { all.push((x.0, x.1, true)); } }
        all.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap());
        for (s0, s1, secondary) in all {
            let i0 = ((s0 / h[si]).floor() as usize).min(nk[si] - 1);
            let i1 = ((s1 / h[si]).ceil() as usize).min(nk[si] - 1);
            if i1 < i0 + 1 { continue; }      // (M2: a short arm too, two knots: every arm of a node can join)
            let mut runs: Vec<(usize, usize)> = Vec::new();
            match window {
                None => runs.push((i0, i1)),
                Some(w) => {
                    let inside = |i: usize| { let p = net.strokes[si].line.at((i as f64 * h[si]).min(len)).0; p[0] >= w[0] && p[0] <= w[2] && p[1] >= w[1] && p[1] <= w[3] };
                    let mut a: Option<usize> = None;
                    for i in i0..=i1 {
                        if inside(i) { if a.is_none() { a = Some(i); } }
                        else if let Some(x) = a.take() { if i - 1 >= x + 1 { runs.push((x, i - 1)); } }
                    }
                    if let Some(x) = a { if i1 >= x + 1 { runs.push((x, i1)); } }
                }
            }
            for (a, b) in runs {
                sec_of[si].push(secs.len());
                secs.push(Sec { si, i0: a, i1: b, s0: a as f64 * h[si], s1: (b as f64 * h[si]).min(len), secondary });
            }
        }
    }
    let sec_at = |si: usize, s: f64| -> Option<usize> {
        sec_of[si].iter().copied().find(|&k| s >= secs[k].s0 - 1e-6 && s <= secs[k].s1 + 1e-6)
    };
    // couplings, in a fixed order: (kind, the strokes' stable ids, the stations in mm)
    let mut cpl: Vec<Cpl> = Vec::new();
    for (ci, c) in net.crossings.iter().enumerate() {
        if let (Some(a), Some(b)) = (sec_at(c.a, c.sa), sec_at(c.b, c.sb)) {
            cpl.push(Cpl { key: (0, net.strokes[c.a].uid, net.strokes[c.b].uid, mm(c.sa), mm(c.sb)), a, b, what: 0, idx: ci });
        }
    }
    for n in 0..net.nodes.len() {
        if ends[n].len() < 2 { continue; }
        let e: Vec<(usize, bool)> = ends[n].iter().copied().filter(|&(si, a)| want(si) && sec_at(si, if a { 0.0 } else { net.strokes[si].len() }).is_some()).collect();
        // (M2: a node moves only with all its arms: one arm left out, every one there is held at the node's ground;
        // a node with some arms in a component and one at Tier A stepped up to 6 m, Newark)
        if e.len() < ends[n].len() { continue; }
        for k in 1..e.len() {
            let sa = sec_at(e[0].0, if e[0].1 { 0.0 } else { net.strokes[e[0].0].len() }).unwrap();
            let sb = sec_at(e[k].0, if e[k].1 { 0.0 } else { net.strokes[e[k].0].len() }).unwrap();
            cpl.push(Cpl { key: (1, net.strokes[e[0].0].uid, net.strokes[e[k].0].uid, e[0].1 as i64, e[k].1 as i64), a: sa, b: sb, what: 1, idx: n });
        }
    }
    for (si, st) in net.strokes.iter().enumerate() {
        if !want(si) { continue; }
        for (start, sn) in [(true, st.snap0), (false, st.snap1)] {
            let Some(sn) = sn else { continue };
            if !want(sn.trunk) { continue; }
            if let (Some(a), Some(b)) = (sec_at(si, snap_station(si, start)), sec_at(sn.trunk, sn.s)) {
                cpl.push(Cpl { key: (2, st.uid, net.strokes[sn.trunk].uid, start as i64, mm(sn.s)), a, b, what: 2, idx: si * 2 + start as usize });
            }
        }
    }
    // (M5) twin decks: a structure knot beside another stroke's structure (near parallel, their carriageways within
    // TWIN_GAP_M of each other, not one over the other): one height there, a coupling per knot. Decks side by side
    // took two profiles 1.7-3.7 m apart (Seal Beach): a step and two parapets between lanes the map puts side by side
    let twins = twin_pairs(net, &h, &nk, &want);
    for (ti, &(a_si, ia, b_si, sb)) in twins.iter().enumerate() {
        let sa = (ia as f64 * h[a_si]).min(net.strokes[a_si].len());
        if let (Some(a), Some(b)) = (sec_at(a_si, sa), sec_at(b_si, sb)) {
            cpl.push(Cpl { key: (3, net.strokes[a_si].uid, net.strokes[b_si].uid, ia as i64, mm(sb)), a, b, what: 3, idx: ti });
        }
    }
    cpl.sort_by(|x, y| x.key.cmp(&y.key));
    let nsec = secs.len();
    // full components: every coupling united (the split rule's input: a function of the component alone, never of
    // what else a read holds)
    let mut fpar: Vec<usize> = (0..nsec).collect();
    for c in &cpl {
        let (ra, rb) = (find(&mut fpar, c.a), find(&mut fpar, c.b));
        if ra != rb { let (lo, hi) = if ra < rb { (ra, rb) } else { (rb, ra) }; fpar[hi] = lo; }
    }
    let full_root: Vec<usize> = (0..nsec).map(|i| find(&mut fpar, i)).collect();
    // never cut: a nose or joint (the branch's row is the trunk's there) and a deck-level node (no common ground
    // height holds both sides)
    let unbreakable: Vec<bool> = cpl.iter().map(|c| c.what == 2 || (c.what == 1 && deck_node[c.idx])).collect();
    let (joined, cuts) = split_components(&secs, &cpl, &full_root, &unbreakable);
    cap_cuts += cuts;
    let mut par: Vec<usize> = (0..nsec).collect();
    for (k, c) in cpl.iter().enumerate() {
        if !joined[k] { continue; }
        let (ra, rb) = (find(&mut par, c.a), find(&mut par, c.b));
        if ra != rb { let (lo, hi) = if ra < rb { (ra, rb) } else { (rb, ra) }; par[hi] = lo; }
    }
    let root: Vec<usize> = (0..nsec).map(|i| find(&mut par, i)).collect();
    Plan { h, nk, secs, sec_of, cpl, joined, root, full_root, ends, deck_node, cap_cuts, twins }
}

pub fn solve(net: &Net, g_of: &dyn Fn(&[P2]) -> Vec<f64>, need: Option<&[bool]>) -> Profiles { solve_w(net, g_of, need, None) }

/// solve() with the Tier B sections cut to a window (plan_w).
pub fn solve_w(net: &Net, g_of: &dyn Fn(&[P2]) -> Vec<f64>, need: Option<&[bool]>, window: Option<[f64; 4]>) -> Profiles {
    solve_obs(net, g_of, None, need, window)
}

/// A structure run of a stroke for the measurements: its knots' points, the road's half width, its level.
pub struct ObsRun { pub si: usize, pub i0: usize, pub pts: Vec<P2>, pub half: f64, pub level: f64 }

/// solve_w with measured deck heights (M2): obs_of(runs) gives per run the measured road surface height at each of
/// its knots (NaN: none; roadz's lidar, BD TOPO, NVDB as today's deck builder reads them), a soft target of a ground
/// knot's weight on those structure knots (OBS_W): the floors, grades and comfort stay as they are.
pub fn solve_obs(net: &Net, g_of: &dyn Fn(&[P2]) -> Vec<f64>, obs_of: Option<&dyn Fn(&[ObsRun]) -> Vec<Vec<f64>>>,
                 need: Option<&[bool]>, window: Option<[f64; 4]>) -> Profiles {
    let ns = net.strokes.len();
    let want = |si: usize| need.map(|v| v[si]).unwrap_or(true);
    let (h, nk, pts) = knot_points(net, need);
    let gz = g_of(&pts);
    let mut g: Vec<Vec<f64>> = vec![Vec::new(); ns];
    let mut k = 0;
    for si in 0..ns { if want(si) { g[si] = gz[k..k + nk[si]].to_vec(); k += nk[si]; } }
    // (M5) the ground under each railway line a structure of a wanted stroke crosses (asked only where there is one:
    // the ground's call order is the input's, as replayed from a dump)
    let rails: Vec<(usize, f64, f64, f64)> = {
        let rf: Vec<&crate::net::RailFloor> = net.rail_floors.iter().filter(|r| want(r.si)).collect();
        if rf.is_empty() { Vec::new() } else {
            let rz = g_of(&rf.iter().map(|r| r.p).collect::<Vec<_>>());
            rf.iter().zip(rz.iter()).filter(|(_, z)| z.is_finite()).map(|(r, &z)| (r.si, r.s, z, r.floor)).collect()
        }
    };
    // (M2) a ground road's ground under a structure crossing over it: where the DEM rises over the line across the
    // structure's width (a surface model holding the deck itself: Canada's HRDEM, Copernicus), that line (today's
    // grading takes such bridges out of the ground too: DECK_GROUND)
    let mut offs_u = Vec::new();
    let mut under_iv: BTreeMap<usize, Vec<(f64, f64)>> = BTreeMap::new();
    for c in &net.crossings {
        let (up, us, lo, ls) = if c.upper == c.a { (c.a, c.sa, c.b, c.sb) } else { (c.b, c.sb, c.a, c.sa) };
        if !want(lo) || g[lo].is_empty() || net.strokes[up].support_at(us).kind != SUP_STRUCT { continue; }
        if net.strokes[lo].support_at(ls).kind != SUP_GROUND { continue; }
        net.strokes[up].offsets(us, &mut offs_u);
        let hw = if offs_u.is_empty() { 5.0 } else { offs_u[0].max(-offs_u[offs_u.len() - 1]) };
        under_iv.entry(lo).or_default().push((ls - hw - UNDER_FILL_M, ls + hw + UNDER_FILL_M));
    }
    // (the crossed ranges of one road merged first: three ramps over one street, each range's ends under the next deck)
    for (lo, mut iv) in under_iv {
        iv.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap());
        let mut merged: Vec<(f64, f64)> = Vec::new();
        for x in iv { if let Some(l) = merged.last_mut() { if x.0 <= l.1 { if x.1 > l.1 { l.1 = x.1; } continue; } } merged.push(x); }
        let m = g[lo].len();
        let hl = h[lo];
        for (a, b) in merged {
            let i0 = ((a / hl).floor().max(0.0) as usize).min(m - 1);
            let i1 = ((b / hl).ceil() as usize).min(m - 1);
            if i1 < i0 + 2 { continue; }
            let (za, zb) = (g[lo][i0], g[lo][i1]);
            for i in (i0 + 1)..i1 {
                let line = za + (zb - za) * ((i - i0) as f64 / (i1 - i0) as f64);
                if g[lo][i] > line + UNDER_FILL_DZ { g[lo][i] = line; }
            }
        }
    }
    for si in 0..ns { if want(si) { level_banks(&net.strokes[si], h[si], &mut g[si]); } }
    let mut ob: Vec<Vec<f64>> = vec![Vec::new(); ns];
    let mut stale: Vec<(usize, f64, f64)> = Vec::new();
    if let Some(f) = obs_of {
        let mut runs: Vec<ObsRun> = Vec::new();
        let mut offs = Vec::new();
        // (not under another structure: a measurement there is the upper deck's top, as today's _covered_by_higher)
        // (but one that lies on the lower deck's own line and leaves the upper one's clearance over it, own_under)
        let mut under: Vec<Vec<(f64, usize, f64)>> = vec![Vec::new(); ns];
        for c in &net.crossings {
            let lo = if c.upper == c.a { c.b } else { c.a };
            let ls = if c.upper == c.a { c.sb } else { c.sa };
            if net.strokes[c.upper].support_at(if c.upper == c.a { c.sa } else { c.sb }).kind == SUP_STRUCT
                && net.strokes[lo].support_at(ls).kind == SUP_STRUCT { under[lo].push((ls, c.upper, if c.upper == c.a { c.sa } else { c.sb })); }
        }
        for si in 0..ns {
            if !want(si) { continue; }
            let st = &net.strokes[si];
            for u in st.sup.iter().filter(|u| u.kind == SUP_STRUCT) {
                let i0 = (u.s0 / h[si] - 1e-6).ceil().max(0.0) as usize;
                let i1 = ((u.s1 / h[si] + 1e-6).floor() as usize).min(nk[si] - 1);
                if i1 < i0 + 1 { continue; }
                let mut r = ObsRun { si, i0, pts: Vec::new(), half: 0.0, level: u.level };
                for i in i0..=i1 { r.pts.push(st.line.at((i as f64 * h[si]).min(st.len())).0); }
                st.offsets(0.5 * (u.s0 + u.s1), &mut offs);
                r.half = if offs.is_empty() { 3.5 } else { offs[0].max(-offs[offs.len() - 1]) };
                runs.push(r);
            }
        }
        let got = f(&runs);
        let mut all: Vec<Vec<f64>> = vec![Vec::new(); ns];
        for (r, z) in runs.iter().zip(got.iter()) {
            if z.len() != r.pts.len() { continue; }
            if all[r.si].is_empty() { all[r.si] = vec![f64::NAN; nk[r.si]]; }
            for (j, &v) in z.iter().enumerate() { if v.is_finite() { all[r.si][r.i0 + j] = v; } }
        }
        for si in 0..ns {
            if all[si].is_empty() { continue; }
            ob[si] = all[si].clone();
            for (i, v) in ob[si].iter_mut().enumerate() {
                let s = i as f64 * h[si];
                if under[si].iter().any(|&(x, ..)| absf(x - s) <= UNDER_OBS_M) { *v = f64::NAN; }
            }
            let clear = ob[si].clone();
            for i in 0..clear.len() {
                let v = all[si][i];
                if clear[i].is_finite() || !v.is_finite() { continue; }
                let s = i as f64 * h[si];
                let free = under[si].iter().filter(|x| absf(x.0 - s) <= UNDER_OBS_M).all(|&(ls, up, us)| {
                    let at = ((us / h[up]).round() as usize).min(nk[up].max(1) - 1);
                    let r = (STALE_NEAR_M / h[up]).ceil() as usize;
                    (0..=r).flat_map(|d| [at.checked_sub(d), Some(at + d)]).flatten()
                        .find_map(|k| all[up].get(k).copied().filter(|z| z.is_finite()))
                        .map(|z| v <= z - least_floor(net, si, ls)).unwrap_or(false)
                });
                if free && own_under(&clear, &all[si], i, h[si], grade_limit(net, si)) { ob[si][i] = v; }
            }
        }
    }
    // (QP 12) a survey older than the bridge: where a structure's measured heights lie on the ground of a road it crosses
    // (closer than any road passes under) and on its own ground there, the survey saw the ground before the interchange
    // was built: that structure is not measured (Indianapolis I-465 / I-69, GitHub #1736: every ramp at the height of the
    // roads it crosses). Every crossing it is measured at has to say so: one low sample (a dropout, a ramp's foot) on a
    // bridge measured well above another road leaves its survey standing
    let mut old: Vec<(usize, usize, bool)> = Vec::new();        // (stroke, its structure in sup, the survey is older here)
    for c in &net.crossings {
        let (up, us, lo, ls) = if c.upper == c.a { (c.a, c.sa, c.b, c.sb) } else { (c.b, c.sb, c.a, c.sa) };
        if c.along || ob[up].is_empty() || g[lo].is_empty() || net.strokes[lo].support_at(ls).kind != SUP_GROUND { continue; }
        if absf(cross(net.strokes[up].line.at(us).1, net.strokes[lo].line.at(ls).1)) < STALE_SIN_MIN { continue; }
        let at = ((us / h[up]).round() as usize).min(ob[up].len() - 1);
        let r = (STALE_NEAR_M / h[up]).ceil() as usize;
        let Some(o) = (0..=r).flat_map(|d| [at.checked_sub(d), Some(at + d)]).flatten()
            .find_map(|i| ob[up].get(i).copied().filter(|v| v.is_finite())) else { continue };
        let few = least_floor(net, lo, ls) - LEAST_DIG_M;
        let Some(k) = net.strokes[up].sup.iter().position(|u| u.kind == SUP_STRUCT && us >= u.s0 && us <= u.s1) else { continue };
        let low = o - at_knots(&g[lo], h[lo], ls) < few && o - at_knots(&g[up], h[up], us) < few;
        match old.iter_mut().find(|x| x.0 == up && x.1 == k) {
            Some(x) => x.2 &= low,
            None => old.push((up, k, low)),
        }
        if std::env::var("ROADSYS_DEBUG_FLOORS").is_ok() {
            eprintln!("survey {:x} at {:.0}: low {}, measured {:.2}, its ground {:.2}, the road under it {:.2}, p {:?}", net.strokes[up].uid, us, low, o,
                      at_knots(&g[up], h[up], us), at_knots(&g[lo], h[lo], ls), c.p);
        }
    }
    for (up, k, low) in old {
        if !low { continue; }
        let u = &net.strokes[up].sup[k];
        // (a survey that has the structure standing over its own ground along a good part of it saw it: a road passing
        // under its first metres is on the embankment's ground there in the elevation, Indiana Toll Road, GitHub #1782)
        let seen = seen_share(&ob[up], &g[up], h[up], u.s0, u.s1);
        if std::env::var("ROADSYS_DEBUG_FLOORS").is_ok() { eprintln!("survey {:x} [{:.0} {:.0}]: seen {:.2}", net.strokes[up].uid, u.s0, u.s1, seen); }
        if seen >= SEEN_SHARE { continue; }
        for (i, v) in ob[up].iter_mut().enumerate() {
            let s = i as f64 * h[up];
            if s >= u.s0 - h[up] && s <= u.s1 + h[up] { *v = f64::NAN; }
        }
        stale.push((up, u.s0, u.s1));
    }
    let pl = plan_w(net, need, window);
    drop_tops(net, &h, &g, &pl.twins, &mut ob);
    let node_z: Vec<f64> = gz[k..].to_vec();
    let cont = struct_cont(net);
    let mut stats = ProfStats { stale: stale.len(), ..Default::default() };
    let mut ends: Vec<Vec<(usize, bool)>> = vec![Vec::new(); net.nodes.len()];
    for (si, st) in net.strokes.iter().enumerate() {
        ends[st.n0].push((si, true));
        ends[st.n1].push((si, false));
    }
    let end_sup = |si: usize, start: bool| { let st = &net.strokes[si]; st.support_at(if start { 0.0 } else { st.len() }).kind };
    let deck_node: Vec<bool> = (0..net.nodes.len()).map(|n| ends[n].len() >= 2 && ends[n].iter().any(|&(si, a)| end_sup(si, a) == SUP_STRUCT)).collect();
    // (QP 15: nor a junction that lies in a tunnel with every road there: the elevation has the hill over it. Fort Pitt's
    // upper deck, 12 m from a service tunnel's junction, was drawn up to that hill, 10 m over the tunnel's mouth, GitHub
    // #1457. The tubes are the tunnels' own solve: nothing drawn parts there)
    // (END_CONT_M inside each road's end: a tunnel's range may stop a rounding short of it)
    let in_bore = |si: usize, start: bool| { let st = &net.strokes[si]; bore_at(st, if start { 0.0 } else { st.len() }).kind == SUP_TUNNEL };
    let bore_node: Vec<bool> = (0..net.nodes.len()).map(|n| !ends[n].is_empty() && ends[n].iter().all(|&(si, a)| in_bore(si, a))).collect();
    let pin_node = |node: usize| ends[node].len() >= 2 && net.fork_at[node].is_none() && !deck_node[node] && !bore_node[node];
    // ---- Tier A, trunks before the strokes snapped to them
    fn depth_of(net: &Net, si: usize, d: usize) -> usize {
        if d >= 8 { return d; }
        let st = &net.strokes[si];
        let mut best = d;
        for sn in [st.snap0, st.snap1].into_iter().flatten() { best = best.max(depth_of(net, sn.trunk, d + 1)); }
        best
    }
    let mut order: Vec<usize> = (0..ns).filter(|&si| want(si)).collect();
    order.sort_by_key(|&si| (depth_of(net, si, 0), net.strokes[si].uid, si));
    let mut z: Vec<Vec<f64>> = vec![Vec::new(); ns];
    let mut keys = vec![0u64; ns];
    let mut comp_cpu = vec![0.0; ns];
    let snap_station = |si: usize, start: bool| -> f64 { let st = &net.strokes[si]; if start { st.cut0 } else { st.len() - st.cut1 } };
    for &si in &order {
        let t0 = crate::cpu_now();
        let st = &net.strokes[si];
        let m = nk[si];
        let mut qp = Qp { n: m, trip: Vec::new(), rhs: vec![0.0; m], cons: Vec::new(), guess: g[si].clone() };
        add_spans(net, &[Span { si, i0: 0, i1: m - 1, base: 0 }], &h, &g, &ob, &cont, false, &mut qp);
        for (start, node) in [(true, st.n0), (false, st.n1)] {
            let kv = if start { 0 } else { m - 1 };
            let snap = if start { st.snap0 } else { st.snap1 };
            if let Some(sn) = snap {
                if !z[sn.trunk].is_empty() {
                    // held at the trunk's Tier A height at the nose / joint (one way: the trunk never reads this)
                    let zt = { let zt = &z[sn.trunk]; at_knots(zt, h[sn.trunk], sn.s) };
                    let mut t = Vec::new();
                    lin_at(0, m, h[si], snap_station(si, start), 1.0, &mut t);
                    add_sq(&mut qp.trip, &mut qp.rhs, &mklin(&t), zt, W_PIN);
                    // (M3: and its knots past the nose, inside the trunk's surface, at the trunk's height there: free,
                    // they carried a climbing ramp's grade on 2.6 m over the motorway it joins, Ottawa 417)
                    for (i, ts) in cut_knots(net, si, start, &sn, h[si], m, h[sn.trunk]) {
                        add_sq(&mut qp.trip, &mut qp.rhs, &mklin(&[(i, 1.0)]), at_knots(&z[sn.trunk], h[sn.trunk], ts), W_PIN);
                    }
                    continue;
                }
            }
            if pin_node(node) { add_sq(&mut qp.trip, &mut qp.rhs, &mklin(&[(kv, 1.0)]), node_z[node], W_PIN); }
        }
        let (zz, key) = qp.solve(&mut stats);
        qp.check(&zz, &mut ProfStats::default());
        z[si] = zz;
        keys[si] = key;
        stats.tier_a += 1;
        stats.knots += m;
        comp_cpu[si] = crate::cpu_now() - t0;
    }
    let tier_a = z.clone();
    // ---- Tier B sections (the approach rule): plan() above, then one solve per component
    stats.cap_cuts = pl.cap_cuts;
    stats.sections = pl.secs.iter().filter(|x| !x.secondary).count();
    stats.secondary = pl.secs.iter().filter(|x| x.secondary).count();
    let (secs, cpl, joined, root) = (&pl.secs, &pl.cpl, &pl.joined, &pl.root);
    let nsec = secs.len();
    let sec_at = |si: usize, s: f64| pl.sec_at(si, s);
    let debug_floors = std::env::var("ROADSYS_DEBUG_FLOORS").is_ok();     // (stderr only: unmet floors listed)
    let mut members: BTreeMap<usize, Vec<usize>> = BTreeMap::new();
    for i in 0..nsec { members.entry(root[i]).or_default().push(i); }
    let mut comp_of = vec![usize::MAX; ns];
    let mut sections: Vec<Vec<(f64, f64, usize)>> = vec![Vec::new(); ns];
    for (cid, (_r, mem)) in members.iter().enumerate() {
        let t0 = crate::cpu_now();
        stats.components += 1;
        stats.tier_b += 1;
        let mut spans: Vec<Span> = Vec::new();
        let mut n = 0;
        let mut ckm = 0.0;
        for &k in mem {
            let x = &secs[k];
            spans.push(Span { si: x.si, i0: x.i0, i1: x.i1, base: n });
            n += x.i1 - x.i0 + 1;
            ckm += (x.s1 - x.s0) / 1000.0;
        }
        if n > stats.biggest_component_knots { stats.biggest_component_knots = n; stats.biggest_component_km = ckm; }
        let var_of = |si: usize, i: usize| -> Option<usize> { spans.iter().find(|sp| sp.si == si && i >= sp.i0 && i <= sp.i1).map(|sp| sp.base + i - sp.i0) };
        let mut guess = vec![0.0; n];
        for sp in &spans { for i in sp.i0..=sp.i1 { guess[sp.base + i - sp.i0] = tier_a[sp.si][i]; } }
        let mut qp = Qp { n, trip: Vec::new(), rhs: vec![0.0; n], cons: Vec::new(), guess };
        add_spans(net, &spans, &h, &g, &ob, &cont, true, &mut qp);
        // stations where a coupling of this component holds a span (no Tier A pin within 3 knots of them)
        let mut held: Vec<(usize, f64)> = Vec::new();
        for (k, c) in cpl.iter().enumerate() {
            if !(joined[k] && root[c.a] == root[mem[0]]) { continue; }
            match c.what {
                0 => { let cr = &net.crossings[c.idx]; held.push((cr.a, cr.sa)); held.push((cr.b, cr.sb)); }
                1 => { for &(o, a) in &ends[c.idx] { held.push((o, if a { 0.0 } else { net.strokes[o].len() })); } }
                3 => { let (a, ia, b, sb) = pl.twins[c.idx]; held.push((a, (ia as f64 * h[a]).min(net.strokes[a].len()))); held.push((b, sb)); }
                _ => {
                    let (si, start) = (c.idx / 2, c.idx % 2 == 1);
                    let st = &net.strokes[si];
                    if let Some(sn) = if start { st.snap0 } else { st.snap1 } { held.push((si, snap_station(si, start))); held.push((sn.trunk, sn.s)); }
                }
            }
        }
        let is_held = |si: usize, s: f64| held.iter().any(|&(o, x)| o == si && absf(x - s) <= 3.0 * h[si]);
        // inner ends held to Tier A (height and slope); stroke ends at a node not coupled here: their Tier A end
        for sp in &spans {
            let m = nk[sp.si];
            let st = &net.strokes[sp.si];
            for (at_lo, i_end) in [(true, sp.i0), (false, sp.i1)] {
                let held = is_held(sp.si, (i_end as f64 * h[sp.si]).min(st.len()));
                let stroke_end = if at_lo { sp.i0 == 0 } else { sp.i1 == m - 1 };
                if !stroke_end && held { continue; }
                if stroke_end {
                    let node = if at_lo { st.n0 } else { st.n1 };
                    let start = at_lo;
                    let coupled = ends[node].len() >= 2 && ends[node].iter().all(|&(o, a)| {
                        (o, a) == (sp.si, start) || sec_at(o, if a { 0.0 } else { net.strokes[o].len() }).map(|k| root[k] == root[mem[0]]).unwrap_or(false)
                    });
                    let snapped = if start { st.snap0.is_some() } else { st.snap1.is_some() };
                    if coupled {
                        if held { continue; }
                        if pin_node(node) { add_sq(&mut qp.trip, &mut qp.rhs, &mklin(&[(var_of(sp.si, i_end).unwrap(), 1.0)]), node_z[node], 10.0 * h[sp.si]); }
                        continue;
                    }
                    // (M2: a node end not coupled to all its arms is held at Tier A whatever else holds it here: the arms
                    // left out stay there; only a snapped end's own nose or joint may hold it instead)
                    if snapped && held { continue; }
                    if snapped || pin_node(node) || ends[node].len() >= 2 {
                        add_sq(&mut qp.trip, &mut qp.rhs, &mklin(&[(var_of(sp.si, i_end).unwrap(), 1.0)]), tier_a[sp.si][i_end], W_PIN);
                    }
                    continue;
                }
                let i2 = if at_lo { i_end + 1 } else { i_end - 1 };
                for i in [i_end, i2] {
                    add_sq(&mut qp.trip, &mut qp.rhs, &mklin(&[(var_of(sp.si, i).unwrap(), 1.0)]), tier_a[sp.si][i], W_PIN);
                }
            }
        }
        // couplings inside the component; floors (one-sided against the lower road's Tier A where it stays out)
        let mut couples: Vec<Lin> = Vec::new();
        let mut twin_terms: Vec<Lin> = Vec::new();
        let mut couple_dbg: Vec<String> = Vec::new();
        let mut floor_dbg: Vec<(usize, String)> = Vec::new();
        // (QP 10, R1) a ground knot's least height under a deck's landing (variable -> bound; the highest of its floors')
        let mut dig_bounds: BTreeMap<usize, f64> = BTreeMap::new();
        for (k, c) in cpl.iter().enumerate() {
            let in_a = root[c.a] == root[mem[0]];
            let in_b = root[c.b] == root[mem[0]];
            if !(in_a || in_b) { continue; }
            match c.what {
                0 => {
                    let cr = &net.crossings[c.idx];
                    let (up, us, lo, ls_) = if cr.upper == cr.a { (cr.a, cr.sa, cr.b, cr.sb) } else { (cr.b, cr.sb, cr.a, cr.sa) };
                    let up_in = sec_at(up, us).map(|x| root[x] == root[mem[0]]).unwrap_or(false);
                    let lo_in = sec_at(lo, ls_).map(|x| root[x] == root[mem[0]]).unwrap_or(false);
                    if !up_in { continue; }
                    let mut t = Vec::new();
                    // (M3: a floor between two decks both measured there at heights it would part (lidar, BD TOPO,
                    // NVDB): the measurement is the truth, no floor; twin decks at two OSM layers, Baltimore I-95)
                    // (the nearest measured knot within MEASURED_NEAR_M: a lower deck's own measurements are left out
                    // where another deck runs over it)
                    let ob_at = |si: usize, s: f64| -> f64 {
                        let o = &ob[si];
                        if o.is_empty() { return f64::NAN; }
                        let c = ((s / h[si]).round() as usize).min(o.len() - 1);
                        let r = (MEASURED_NEAR_M / h[si]).ceil() as usize;
                        for d in 0..=r {
                            if c >= d && o[c - d].is_finite() { return o[c - d]; }
                            if c + d < o.len() && o[c + d].is_finite() { return o[c + d]; }
                        }
                        f64::NAN
                    };
                    let (ou, ol) = (ob_at(up, us), ob_at(lo, ls_));
                    if ou.is_finite() && ol.is_finite() && ou - ol < cr.floor - MEASURED_APART_M { stats.floors_measured_out += 1; continue; }
                    // (M5: a measured deck over a road: the clearance it measures over the lower road's own profile is
                    // the floor where that is less: neither the deck lifted off its measurement nor the road under it dug
                    // out (a street under the JFX's measured viaduct was dug 0.9 m for a floor the real deck does not keep)
                    let mut floor = cr.floor;
                    let mut measured = false;
                    // (QP 12: both measured, a little closer than the floor: their own distance is the floor (the drawn
                    // depth is fitted to it, fitdepth.rs); held to the whole floor, ramps stood up to 2 m off the lidar)
                    if ou.is_finite() && ol.is_finite() && ou - ol < floor {
                        floor = ou - ol;
                        measured = true;
                        stats.floors_measured += 1;
                    }
                    if ou.is_finite() && !ol.is_finite() && !tier_a[lo].is_empty() {
                        let have = ou - at_knots(&tier_a[lo], h[lo], ls_);
                        if have < floor {
                            if have < MEASURED_MIN_CLEAR_M { stats.floors_measured_out += 1; continue; }
                            // (QP 12: a bare-earth model lies high close to an abutment: within LEAST_DIG_M of a
                            // passable road the lower one gives way as far as that, not as far as the whole floor)
                            let least = least_floor(net, lo, ls_).min(floor);
                            floor = if have < least && have >= least - LEAST_DIG_M { least } else { have };
                            measured = true;
                            stats.floors_measured += 1;
                        }
                    }
                    let su = sec_at(up, us).unwrap();
                    let spu = spans.iter().find(|sp| sp.si == up && sp.i0 == secs[su].i0).copied().unwrap();
                    lin_sec(&spu, h[up], us, 1.0, &mut t);
                    let mut bound = floor;
                    if cr.stacked { bound -= DECK_DEPTH - STACK_DEPTH; stats.stacked += 1; }
                    let true_floor = bound;
                    // feasibility (M2): the most the grades can open between the two from their sections' held ends
                    // (the upper climbing from each end at its class limit, the lower falling from each of its own);
                    // a floor past it is relaxed to it and recorded (an unreachable floor fought the pins: ramps)
                    let ach_hi = { let (i0, i1) = (spu.i0, spu.i1); let gl = grade_limit(net, up);
                        let (a, b) = (tier_a[up][i0] + gl * (us - i0 as f64 * h[up]).max(0.0), tier_a[up][i1] + gl * (i1 as f64 * h[up] - us).max(0.0));
                        if a < b { a } else { b } };
                    // (QP 10, R1) at a deck's landing: the dig credited (the top is not a limit on the deck: an overpass's
                    // approach embankment past its mapped end lifts it, the 72 m deck over a motorway below)
                    let (dig, _top) = landing_dig(net, &g, &h, &cont, up, us, lo, ls_, true_floor);
                    let joint = lo_in && joined[k];
                    let lo_floor;
                    if joint {
                        let sl = sec_at(lo, ls_).unwrap();
                        let spl = spans.iter().find(|sp| sp.si == lo && sp.i0 == secs[sl].i0).copied().unwrap();
                        lin_sec(&spl, h[lo], ls_, -1.0, &mut t);
                        let gl = grade_limit(net, lo);
                        let (a, b) = (tier_a[lo][spl.i0] - gl * (ls_ - spl.i0 as f64 * h[lo]).max(0.0), tier_a[lo][spl.i1] - gl * (spl.i1 as f64 * h[lo] - ls_).max(0.0));
                        let mut lf = if a > b { a } else { b };
                        if net.strokes[lo].support_at(ls_).kind == SUP_GROUND {
                            // (QP 10, R1: at a deck's landing less or no dig is credited: the floor relaxes instead)
                            // (QP 17: nor is a dig under the sea credited)
                            let gl_ = at_knots(&g[lo], h[lo], ls_);
                            let gd = off_sea(gl_, gl_ - dig);
                            if gd > lf { lf = gd; }
                            // (and the lower road's ground knots under the deck's face may dip only that far)
                            for (i, b) in landing_knot_bounds(net, &g, &h, &cont, up, us, lo, ls_, true_floor, spl.i0, spl.i1) {
                                let v = spl.base + i - spl.i0;
                                let e = dig_bounds.entry(v).or_insert(b);
                                if b > *e { *e = b; }
                            }
                        }
                        lo_floor = lf;
                    } else {
                        if tier_a[lo].is_empty() { continue; }      // (the lower road is not built here)
                        lo_floor = at_knots(&tier_a[lo], h[lo], ls_);
                        bound += lo_floor;
                    }
                    let reach = ach_hi - lo_floor - FLOOR_SLACK;
                    let mut orig = f64::NAN;
                    if true_floor > reach {
                        let r = true_floor - reach.max(0.0);
                        stats.floors_relaxed += 1;
                        if r > stats.floor_relax_max_m { stats.floor_relax_max_m = r; }
                        orig = bound;
                        bound -= r;
                    }
                    if debug_floors {
                        let (su, sl) = (net.strokes[up].support_at(us), net.strokes[lo].support_at(ls_));
                        floor_dbg.push((qp.cons.len(), format!("up cls {} sup {} kmh {} s {:.0}/{:.0} | lo cls {} sup {} s {:.0}/{:.0} | floor {:.2} joined {} lo_in {} p {:.0},{:.0}",
                            net.strokes[up].cls, su.kind, net.strokes[up].kmh, us, net.strokes[up].len(), net.strokes[lo].cls, sl.kind, ls_, net.strokes[lo].len(), cr.floor, joined[k], lo_in, cr.p[0], cr.p[1])));
                    }
                    qp.cons.push(Ineq { f: mklin(&t), bound, ge: true, w: W_FLOOR, kind: 4, orig });
                    // (QP 8) the face: the upper at the lower's edges over the lower's crossing point, the lower at the
                    // upper's edges under the upper's; each relaxed to its own reach as the centre is (a measured
                    // deck keeps its measurement; the along floors are every 10 m already)
                    if !cr.along && !measured {
                        let (du, dl, c) = face_reach(net, up, us, lo, ls_);
                        let gl_up = grade_limit(net, up);
                        let (u0, u1) = (spu.i0 as f64 * h[up], spu.i1 as f64 * h[up]);
                        let spl = if joint { sec_at(lo, ls_).map(|sl| spans.iter().find(|sp| sp.si == lo && sp.i0 == secs[sl].i0).copied().unwrap()) } else { None };
                        let gl_lo = grade_limit(net, lo);
                        let lo_len = net.strokes[lo].len();
                        // (QP 9) matching points: the lower road under the upper's point, not at the crossing's centre
                        // (face_pairs); a point moved by its section's end takes its partner with it
                        let (l0, l1) = match spl { Some(spl) => (spl.i0 as f64 * h[lo], spl.i1 as f64 * h[lo]), None => (0.0, lo_len) };
                        for (xu, xl) in face_pairs(us, ls_, du, dl, c, (u0, u1), (l0, l1)) {
                            let mut te = Vec::new();
                            lin_sec(&spu, h[up], xu, 1.0, &mut te);
                            let ach = { let (a, b) = (tier_a[up][spu.i0] + gl_up * (xu - u0).max(0.0), tier_a[up][spu.i1] + gl_up * (u1 - xu).max(0.0)); if a < b { a } else { b } };
                            let (dig_e, _) = landing_dig(net, &g, &h, &cont, up, xu, lo, clampf(xl, 0.0, lo_len), true_floor);
                            let (lf, mut be);
                            if let Some(spl) = spl {
                                let (l0, l1) = (spl.i0 as f64 * h[lo], spl.i1 as f64 * h[lo]);
                                let xl = clampf(xl, l0, l1);
                                lin_sec(&spl, h[lo], xl, -1.0, &mut te);
                                let (a, b) = (tier_a[lo][spl.i0] - gl_lo * (xl - l0).max(0.0), tier_a[lo][spl.i1] - gl_lo * (l1 - xl).max(0.0));
                                let mut v = if a > b { a } else { b };
                                if net.strokes[lo].support_at(xl).kind == SUP_GROUND {
                                    let gl_ = at_knots(&g[lo], h[lo], xl);
                                    let gd = off_sea(gl_, gl_ - dig_e);
                                    if gd > v { v = gd; }
                                }
                                lf = v;
                                be = true_floor;
                            } else {
                                lf = at_knots(&tier_a[lo], h[lo], clampf(xl, 0.0, lo_len));
                                be = true_floor + lf;
                            }
                            let reach_e = ach - lf - FLOOR_SLACK;
                            let mut orig_e = f64::NAN;
                            if true_floor > reach_e { orig_e = be; be -= true_floor - reach_e.max(0.0); }
                            qp.cons.push(Ineq { f: mklin(&te), bound: be, ge: true, w: W_FLOOR, kind: 5, orig: orig_e });
                        }
                    }
                }
                _ if !(in_a && in_b && joined[k]) => {}
                1 => {
                    let nd = c.idx;
                    let e: Vec<(usize, bool)> = ends[nd].iter().copied().filter(|&(si, a)| want(si) && sec_at(si, if a { 0.0 } else { net.strokes[si].len() }).is_some()).collect();
                    let (k0, k1) = (&e[0], e.iter().find(|x| net.strokes[x.0].uid == c.key.2 && x.1 as i64 == c.key.4).unwrap());
                    let va = var_of(k0.0, if k0.1 { 0 } else { nk[k0.0] - 1 });
                    let vb = var_of(k1.0, if k1.1 { 0 } else { nk[k1.0] - 1 });
                    if let (Some(va), Some(vb)) = (va, vb) { couples.push(mklin(&[(va, 1.0), (vb, -1.0)])); couple_dbg.push(format!("node {} at {:?} deck {}", nd, net.nodes[nd].p, deck_node[nd])); }
                }
                3 => {
                    let (a, ia, b, sb) = pl.twins[c.idx];
                    // (both measured there, more than TWIN_OBS_DZ_M apart: decks at two heights, the measurements kept)
                    // (at the nearest place beside this one where both are measured: one deck's measurements begin at its own
                    // first knot, some metres past the other's, and none is taken under a bridge over them, UNDER_OBS_M. A
                    // pair there was held together: a ramp 1.4 m over its measurement. The lesser of two knots on each
                    // side, so one stray measurement parts nothing; farther than TWIN_OBS_NEAR_M both sides must agree)
                    let pa = (ia as f64 * h[a]).min(net.strokes[a].len());
                    let way = if dot(net.strokes[a].line.at(pa).1, net.strokes[b].line.at(sb).1) < 0.0 { -1.0 } else { 1.0 };
                    let both = |d: i64| -> Option<f64> {
                        let i = ia as i64 + d;
                        let j = ((sb + way * d as f64 * h[a]) / h[b]).round();
                        if i < 0 || j < 0.0 { return None; }
                        let (x, y) = (ob[a].get(i as usize)?, ob[b].get(j as usize)?);
                        if x.is_finite() && y.is_finite() { Some(absf(x - y)) } else { None }
                    };
                    let (near, gap) = ((TWIN_OBS_NEAR_M / h[a]).ceil() as i64, (TWIN_OBS_GAP_M / h[a]).ceil() as i64);
                    let side = |e: i64| -> Option<(i64, f64)> {
                        let d = (1..=gap).find(|&d| both(e * d).is_some())?;
                        Some((d, both(e * d)?.min(both(e * (d + 1)).unwrap_or(f64::INFINITY))))
                    };
                    let apart = both(0).or_else(|| match (side(1), side(-1)) {
                        (Some((d, x)), Some((e, y))) if (d == e && d <= near) || (d.min(e) > near && d + e <= gap) => Some(x.min(y)),
                        (Some((d, x)), Some((e, y))) if d.min(e) <= near => Some(if d < e { x } else { y }),
                        (Some((d, x)), None) | (None, Some((d, x))) if d <= near => Some(x),
                        _ => None,
                    });
                    if apart.map(|v| v > TWIN_OBS_DZ_M).unwrap_or(false) { continue; }
                    let spa = spans.iter().find(|sp| sp.si == a && ia >= sp.i0 && ia <= sp.i1).copied();
                    let spb = spans.iter().find(|sp| sp.si == b && sb >= sp.i0 as f64 * h[b] - 1e-6 && sb <= sp.i1 as f64 * h[b] + 1e-6).copied();
                    let (Some(spa), Some(spb)) = (spa, spb) else { continue };
                    let mut t = vec![(spa.base + ia - spa.i0, 1.0)];
                    lin_sec(&spb, h[b], sb, -1.0, &mut t);
                    twin_terms.push(mklin(&t));
                }
                _ => {
                    let (si, start) = (c.idx / 2, c.idx % 2 == 1);
                    let st = &net.strokes[si];
                    let sn = if start { st.snap0 } else { st.snap1 }.unwrap();
                    let (sa, sb) = (sec_at(si, snap_station(si, start)).unwrap(), sec_at(sn.trunk, sn.s).unwrap());
                    let spa = spans.iter().find(|sp| sp.si == si && sp.i0 == secs[sa].i0).copied().unwrap();
                    let spb = spans.iter().find(|sp| sp.si == sn.trunk && sp.i0 == secs[sb].i0).copied().unwrap();
                    let mut t = Vec::new();
                    lin_sec(&spa, h[si], snap_station(si, start), 1.0, &mut t);
                    lin_sec(&spb, h[sn.trunk], sn.s, -1.0, &mut t);
                    couples.push(mklin(&t));
                    couple_dbg.push(format!("nose branch {} trunk {} at {:?} joint {}", si, sn.trunk, net.strokes[si].line.at(snap_station(si, start)).0, sn.joint));
                }
            }
        }
        // (QP 10, R1) the landing's dig bounds, by variable (the same weight and kind as add_spans' DIG_MAX bound)
        for (&v, &b) in &dig_bounds {
            qp.cons.push(Ineq { f: mklin(&[(v, 1.0)]), bound: b, ge: true, w: W_SIDE, kind: 3, orig: f64::NAN });
        }
        // (M3) a branch's knots past its nose lie on its trunk's surface: coupled to the trunk where the trunk is in
        // this component, else held at the trunk's Tier A
        for sp in &spans {
            let st = &net.strokes[sp.si];
            for (start, sn) in [(true, st.snap0), (false, st.snap1)] {
                let Some(sn) = sn else { continue };
                if tier_a[sn.trunk].is_empty() { continue; }
                for (i, ts) in cut_knots(net, sp.si, start, &sn, h[sp.si], nk[sp.si], h[sn.trunk]) {
                    if i < sp.i0 || i > sp.i1 { continue; }
                    let v = sp.base + i - sp.i0;
                    let ht = h[sn.trunk];
                    match spans.iter().find(|q| q.si == sn.trunk && ts >= q.i0 as f64 * ht - 1e-6 && ts <= q.i1 as f64 * ht + 1e-6) {
                        Some(q) => { let mut t = vec![(v, 1.0)]; lin_sec(q, ht, ts, -1.0, &mut t); couples.push(mklin(&t)); couple_dbg.push(format!("cut knot {} of {}", i, sp.si)); }
                        None => add_sq(&mut qp.trip, &mut qp.rhs, &mklin(&[(v, 1.0)]), at_knots(&tier_a[sn.trunk], ht, ts), W_PIN),
                    }
                }
            }
        }
        // (M5) railway floors: the deck over the line's ground by its clearance + the structure's depth (the line
        // never moves); a measured deck keeps the clearance it measures where that is less (as over a road)
        for &(si, s, ground, floor) in &rails {
            let Some(sp) = spans.iter().find(|sp| sp.si == si && s >= sp.i0 as f64 * h[si] - 1e-6 && s <= sp.i1 as f64 * h[si] + 1e-6).copied() else { continue };
            // (a line whose ground stands at or over the deck's own ground there runs over it, on a bridge or a bank
            // the map does not tag: no floor under it)
            if ground > at_knots(&tier_a[si], h[si], s) - RAIL_UNDER_M { stats.floors_measured_out += 1; continue; }
            // (QP 14, #1457: nor higher than the deck can stand that close before a tunnel: Pittsburgh's lower deck was
            // lifted 9 m over a siding 10 m before its portal, the line's ground there the portal's own slope)
            let mut b = (ground + floor).min(portal_cap(net, &ends, &g, &h, si, s));
            let i = ((s / h[si]).round() as usize).min(nk[si].saturating_sub(1));
            if let Some(&o) = ob[si].get(i) {
                if o.is_finite() && o < b {
                    if o - ground < MEASURED_MIN_CLEAR_M { stats.floors_measured_out += 1; continue; }
                    b = o;
                    stats.floors_measured += 1;
                }
            }
            let mut t = Vec::new();
            lin_sec(&sp, h[si], s, 1.0, &mut t);
            qp.cons.push(Ineq { f: mklin(&t), bound: b, ge: true, w: W_FLOOR, kind: 4, orig: f64::NAN });
            stats.crossings += 1;
        }
        for f in &couples { add_sq(&mut qp.trip, &mut qp.rhs, f, 0.0, W_COUPLE); }
        for f in &twin_terms { add_sq(&mut qp.trip, &mut qp.rhs, f, 0.0, W_TWIN); }
        let (zz, key) = qp.solve(&mut stats);
        qp.check(&zz, &mut stats);
        if std::env::var("ROADSYS_DEBUG_RAILS").is_ok() {
            for &(si, s, ground, floor) in &rails {
                let Some(sp) = spans.iter().find(|sp| sp.si == si && s >= sp.i0 as f64 * h[si] - 1e-6 && s <= sp.i1 as f64 * h[si] + 1e-6).copied() else { continue };
                let mut t = Vec::new();
                lin_sec(&sp, h[si], s, 1.0, &mut t);
                let z = mklin(&t).val(&zz);
                let p = net.strokes[si].line.at(s).0;
                eprintln!("rail floor at {:.0},{:.0}: ground {:.2} floor {:.2} deck {:.2} short {:.2} tierA {:.2}", p[0], p[1], ground, floor, z, ground + floor - z, at_knots(&tier_a[si], h[si], s));
            }
        }
        if std::env::var("ROADSYS_DEBUG_COMFORT").is_ok() {
            for c in &qp.cons {
                if c.kind != 2 { continue; }
                let v = c.f.val(&zz);
                let short = if c.ge { c.bound - v } else { v - c.bound };
                if !(short > 0.5 * absf(c.bound) + 0.002) { continue; }
                let var = c.f.t[1].0;
                let sp = spans.iter().find(|sp| var >= sp.base && var <= sp.base + sp.i1 - sp.i0).unwrap();
                let i = sp.i0 + var - sp.base;
                let st = &net.strokes[sp.si];
                let s = (i as f64 * h[sp.si]).min(st.len());
                let d_end = (i - sp.i0).min(sp.i1 - i);
                let held_here = is_held(sp.si, s);
                let d_sup = st.sup.iter().map(|u| absf(s - u.s0).min(absf(s - u.s1))).fold(f64::INFINITY, f64::min);
                let sup = st.support_at(s).kind;
                eprintln!("comfort cls {} kmh {} sup {} d_end {} held {} d_sup {:.0} short {:.4} bound {:.4} g {:.2} z {:.2} ta {:.2}", st.cls, st.kmh, sup, d_end, held_here, d_sup, short, c.bound, g[sp.si][i], zz[var], tier_a[sp.si][i]);
            }
        }
        for (k, msg) in &floor_dbg {
            let c = &qp.cons[*k];
            let short = c.bound - c.f.val(&zz);
            if short > 0.05 { eprintln!("floor short {:.2} | {}", short, msg); }
        }
        for (ci, f) in couples.iter().enumerate() {
            let e = absf(f.val(&zz)) * 1000.0;
            if e > stats.couple_max_mm { stats.couple_max_mm = e; }
            if e > 100.0 && debug_floors { eprintln!("coupling {} off {:.0} mm: {:?}", ci, e, &couple_dbg[ci]); }
        }
        stats.knots += n;
        let dt = crate::cpu_now() - t0;
        for sp in &spans {
            for i in sp.i0..=sp.i1 { z[sp.si][i] = zz[sp.base + i - sp.i0]; }
            keys[sp.si] ^= key.rotate_left((sp.i0 % 61) as u32);
            if comp_of[sp.si] == usize::MAX { comp_of[sp.si] = cid; }
            sections[sp.si].push((secs.iter().find(|x| x.si == sp.si && x.i0 == sp.i0).map(|x| x.s0).unwrap_or(0.0), (sp.i1 as f64 * h[sp.si]).min(net.strokes[sp.si].len()), cid));
            comp_cpu[sp.si] += dt;
        }
    }
    Profiles { h, z, comp_of, comp_cpu, keys, sections, stats, g, ob, tier_a, stale }
}

/// (M3) A snapped stroke's knots past its nose (inside its trunk's surface: the first cut0 m at a start snap, the last
/// cut1 m at an end snap), each with the trunk station its point projects to (searched round the nose's station).
fn cut_knots(net: &Net, si: usize, start: bool, sn: &crate::net::Snap, h: f64, m: usize, ht: f64) -> Vec<(usize, f64)> {
    let st = &net.strokes[si];
    let len = st.len();
    let cut = if start { st.cut0 } else { st.cut1 };
    let mut out = Vec::new();
    if !(cut > 1e-3) || m < 2 { return out; }
    let tr = &net.strokes[sn.trunk];
    let (t0, t1) = ((sn.s - cut - 60.0).max(0.0), (sn.s + cut + 60.0).min(tr.len()));
    for i in 0..m {
        let s = (i as f64 * h).min(len);
        let inside = if start { s < cut - 1e-6 } else { s > len - cut + 1e-6 };
        if !inside { continue; }
        let (ts, _off) = tr.line.project(st.line.at(s).0, t0, t1);
        let _ = ht;
        out.push((i, ts));
    }
    out
}

fn at_knots(z: &[f64], h: f64, s: f64) -> f64 {
    if z.is_empty() { return 0.0; }
    if z.len() == 1 { return z[0]; }
    let f = clampf(s / h, 0.0, (z.len() - 1) as f64);
    let i = (f as usize).min(z.len() - 2);
    let u = f - i as f64;
    z[i] * (1.0 - u) + z[i + 1] * u
}

/// The form of station s on a span (linear between its knots, clamped to the span).
fn lin_sec(sp: &Span, h: f64, s: f64, sign: f64, t: &mut Vec<(usize, f64)>) {
    let f = clampf(s / h, sp.i0 as f64, sp.i1 as f64);
    let i = (f as usize).clamp(sp.i0, sp.i1.saturating_sub(1).max(sp.i0));
    let u = f - i as f64;
    if sp.i1 == sp.i0 { t.push((sp.base, sign)); return; }
    t.push((sp.base + i - sp.i0, sign * (1.0 - u)));
    t.push((sp.base + i + 1 - sp.i0, sign * u));
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A problem's rows kept from round to round (Sym) give every bit of the solution by the matrix entries sorted and
    /// summed anew: base terms, limits that widen a row's envelope, limits on one variable twice.
    #[test]
    fn rounds_from_kept_rows_equal_the_entries_summed_anew() {
        let anew = |pos: &[usize], trip: &[(usize, usize, f64)], rhs: &[f64]| -> Option<Vec<f64>> {
            let n = pos.len();
            let mut low: Vec<(usize, usize, f64)> = trip.iter().map(|&(i, j, v)| (pos[i], pos[j], v)).filter(|x| x.0 >= x.1).collect();
            low.sort_by(|x, y| (x.0, x.1).cmp(&(y.0, y.1)));
            let mut first: Vec<usize> = (0..n).collect();
            for &(r, c, _) in &low { if c < first[r] { first[r] = c; } }
            let mut m = vec![vec![0.0; n]; n];
            for &(r, c, v) in &low { m[r][c] += v; }
            let mut d = vec![0.0; n];
            for i in 0..n {
                for j in first[i]..i {
                    let mut acc = m[i][j];
                    for k in first[i].max(first[j])..j { acc -= m[i][k] * d[k] * m[j][k]; }
                    m[i][j] = acc / d[j];
                }
                let mut acc = m[i][i];
                for k in first[i]..i { acc -= m[i][k] * m[i][k] * d[k]; }
                if !(acc > 0.0) || !acc.is_finite() { return None; }
                d[i] = acc;
            }
            let mut y = vec![0.0; n];
            for i in 0..n { y[pos[i]] = rhs[i]; }
            for i in 0..n { for k in first[i]..i { y[i] -= m[i][k] * y[k]; } }
            for i in 0..n { y[i] /= d[i]; }
            for i in (0..n).rev() { for k in first[i]..i { y[k] -= m[i][k] * y[i]; } }
            Some((0..n).map(|i| y[pos[i]]).collect())
        };
        let mut seed = 7u64;
        let mut rnd = |m: usize| { seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407); (seed >> 33) as usize % m };
        let mut solved = 0;
        for case in 0..200 {
            let n = 2 + rnd(30);
            let mut pos: Vec<usize> = (0..n).collect();
            for i in (1..n).rev() { pos.swap(i, rnd(i + 1)); }
            let (mut trip, mut rhs) = (Vec::new(), vec![0.0; n]);
            // (one variable in ten cases without a term of its own: not solvable until a limit holds it, if one does)
            for i in 0..n {
                if case % 10 == 0 && i == 0 { continue; }
                add_sq(&mut trip, &mut rhs, &mklin(&[(i, 1.0)]), rnd(1000) as f64 * 0.013, 0.1 + rnd(9) as f64 * 0.37);
            }
            for _ in 0..n {
                let (a, b) = (1 + rnd(n - 1), 1 + rnd(n - 1));
                add_sq(&mut trip, &mut rhs, &mklin(&[(a, 1.0), (b, -0.7)]), 0.3, 1.0 / (1 + rnd(7)) as f64);
            }
            let cons: Vec<Ineq> = (0..rnd(12)).map(|_| Ineq {
                f: mklin(&[(rnd(n), 0.3), (rnd(n), 0.7), (rnd(n), -1.0)]), bound: rnd(50) as f64 * 0.11, ge: true, w: 1e3 * (1 + rnd(5)) as f64, kind: 1, orig: f64::NAN }).collect();
            let sym = Sym::new(&pos, &trip, &rhs);
            for round in 0..3 {
                let held: Vec<&Ineq> = cons.iter().enumerate().filter(|(k, _)| round == 0 || (k + round) % 3 == 0).map(|x| x.1).collect();
                let (mut t, mut r) = (trip.clone(), rhs.clone());
                for c in &held { add_sq(&mut t, &mut r, &c.f, c.bound, c.w); }
                let bits = |v: Option<Vec<f64>>| v.map(|v| v.iter().map(|x| x.to_bits()).collect::<Vec<_>>());
                let want = bits(anew(&pos, &t, &r));
                solved += want.is_some() as usize;
                assert_eq!(bits(sym.solve(held.iter().copied())), want, "case {} round {}", case, round);
            }
        }
        assert!(solved > 500 && solved < 600, "{}", solved);
    }

    /// (M3) The active set lets a limit go once the solution leaves it on its feasible side: x0 >= 1 and x0 - x1 >= 3
    /// with both pulled to 0 end at (1.5, -1.5) (only the second binds), not with x0 held at 1 as penalty rounds kept it.
    #[test]
    fn a_limit_left_slack_leaves_the_active_set() {
        let mut qp = Qp { n: 2, trip: vec![(0, 0, 1.0), (1, 1, 1.0)], rhs: vec![0.0, 0.0], cons: Vec::new(), guess: vec![0.0, 0.0] };
        qp.cons.push(Ineq { f: mklin(&[(0, 1.0)]), bound: 1.0, ge: true, w: 1e7, kind: 1, orig: f64::NAN });
        qp.cons.push(Ineq { f: mklin(&[(0, 1.0), (1, -1.0)]), bound: 3.0, ge: true, w: 1e7, kind: 1, orig: f64::NAN });
        store_clear();
        let (z, _) = qp.solve(&mut ProfStats::default());
        assert!(absf(z[0] - 1.5) < 2e-3 && absf(z[1] + 1.5) < 2e-3, "{:?}", z);
    }

    fn seg(fid: &str, pts: &[[f64; 2]], bridge: Option<(f64, f64)>) -> crate::io::Seg {
        crate::io::Seg { fid: fid.into(), code: "US".into(), cls_s: "secondary".into(), pave: 7.0, drive: 7.0, inferred: 2, cls: 4, dir: 1,
              lanes: 2, lfw: -1, lbw: -1, kmh: 60.0, lane_w: 3.5, pts: pts.to_vec(), cons: Vec::new(),
              bridge: bridge.into_iter().collect(), level: bridge.map(|b| vec![(b.0, b.1, 1.0)]).unwrap_or_default(), ..Default::default() }
    }

    /// (M5) A deck over a railway line stands its clearance + its depth over the line's ground; without the line,
    /// it stays near the ground.
    #[test]
    fn a_deck_clears_the_railway_under_it() {
        let solve_with = |rails: Vec<(Vec<P2>, f64)>| {
            let place = crate::io::Place { segs: vec![seg("p", &[[-600.0, 0.0], [600.0, 0.0]], Some((0.45, 0.55)))], rails, ..Default::default() };
            let net = crate::net::build(&place, &[0]);
            store_clear();
            // (the line in a 30 m cutting 6 m deep: under the deck's own ground, which spans it)
            let g = |p: &[P2]| -> Vec<f64> { p.iter().map(|q| if q[0].abs() < 15.0 { 4.0 } else { 10.0 }).collect() };
            let pr = solve(&net, &g, None);
            let (s, _) = net.strokes[0].line.project([0.0, 0.0], 0.0, net.strokes[0].len());
            (pr.at(0, s), net.rail_floors.len())
        };
        let (z0, n0) = solve_with(vec![]);
        assert_eq!(n0, 0);
        assert!(z0 < 13.0, "{z0}");
        let (z1, n1) = solve_with(vec![(vec![[0.0, -50.0], [0.0, 50.0]], 7.0)]);
        assert_eq!(n1, 1);
        assert!(z1 >= 4.0 + 7.0 + crate::net::DECK_FULL_M - 0.1, "{z1}");
    }

    /// The railway pieces and stroke pieces passed over by their boxes cross nothing: a line that ends right on the
    /// deck's axis, one that crosses at the deck's corner of a bend and one along a skew count; one that stops 1 cm
    /// short of the axis, or crosses where the road is on the ground, does not.
    #[test]
    fn a_railway_that_just_reaches_the_deck_counts() {
        let floors = |rail: Vec<P2>| {
            let place = crate::io::Place { segs: vec![seg("p", &[[-600.0, 0.0], [0.0, 0.0], [600.0, 80.0]], Some((0.4, 0.6)))], rails: vec![(rail, 7.0)], ..Default::default() };
            crate::net::build(&place, &[0]).rail_floors.len()
        };
        assert_eq!(floors(vec![[-50.0, -40.0], [-50.0, 0.0]]), 1);
        assert_eq!(floors(vec![[-50.0, -40.0], [-50.0, -0.01]]), 0);
        assert!(floors(vec![[0.0, -40.0], [0.0, 40.0]]) >= 1);
        assert_eq!(floors(vec![[-900.0, -900.0], [-700.0, -800.0], [-60.0, -20.0], [-20.0, 20.0], [700.0, 900.0]]), 1);
        assert_eq!(floors(vec![[-400.0, -40.0], [-400.0, 40.0]]), 0);
        assert_eq!(floors(vec![[-900.0, 300.0], [900.0, 300.0]]), 0);
    }

    /// (QP 14, #1457) A lower deck passes under another one and leads into a tunnel; past the crossing the survey saw the
    /// upper deck, 10 m over the tunnel's portal: those heights are not its own. Measured where it can be, it keeps them.
    /// And a railway just before the portal, its ground there the portal's slope, does not lift it over the portal.
    #[test]
    fn a_lower_deck_is_not_measured_on_the_one_above() {
        let solve_with = |own: bool, rail: bool| {
            let mut lo = seg("lo", &[[-600.0, 0.0], [600.0, 0.0]], Some((0.25, 0.75)));
            lo.tunnel = vec![(0.755, 1.0)];
            lo.level.push((0.755, 1.0, -1.0));
            lo.cls_s = "motorway".into();
            lo.cls = 1;
            lo.kmh = 100.0;
            let mut up = seg("up", &[[-200.0, -400.0], [200.0, 400.0]], Some((0.05, 0.95)));
            up.level = vec![(0.05, 0.95, 2.0)];
            let rails = if rail { vec![(vec![[290.0, -50.0], [290.0, 50.0]], 7.0)] } else { vec![] };
            let place = crate::io::Place { segs: vec![lo, up], rails, ..Default::default() };
            let net = crate::net::build(&place, &[0, 1]);
            store_clear();
            let g = |p: &[P2]| -> Vec<f64> { p.iter().map(|q| if q[1].abs() > 1.0 { 48.0 } else if q[0] > 280.0 { 40.0 } else if q[0] < -299.0 { 32.0 } else { 20.0 }).collect() };
            let obs = |runs: &[ObsRun]| -> Vec<Vec<f64>> {
                runs.iter().map(|r| r.pts.iter().map(|q| {
                    if r.level > 1.5 { 50.0 } else if q[0] > 180.0 && q[0] < 285.0 { if own { 42.0 } else { 50.0 } } else { f64::NAN }
                }).collect()).collect()
            };
            let pr = solve_obs(&net, &g, Some(&obs), None, None);
            let si = net.strokes.iter().position(|st| absf(st.line.at(1.0).0[1]) < 1.0).unwrap();
            let at = |x: f64| { let (s, _) = net.strokes[si].line.project([x, 0.0], 0.0, net.strokes[si].len()); pr.at(si, s) };
            (at(0.0), at(220.0), at(280.0))
        };
        let (cross, mid, end) = solve_with(false, false);
        assert!(cross < 45.0 && mid < 45.0 && end < 43.0, "{cross} {mid} {end}");
        let (_, mid, _) = solve_with(true, false);
        assert!(absf(mid - 42.0) < 0.5, "{mid}");
        let (_, _, end) = solve_with(false, true);
        assert!(end < 45.0, "{end}");
    }

    /// A lower deck measured under the one over it too, on its own line: it lies as measured there. Where the survey saw
    /// the upper deck, or something that does not lead on to the deck's own measurements, it does not count. `end`: the
    /// lower road ends 20 m past the crossing.
    #[test]
    fn a_lower_deck_measured_under_the_one_above_lies_there() {
        let own = |x: f64| 24.0 - 0.03 * absf(x);
        let solve_over = |top: f64, end: bool, slope: f64, seen: &dyn Fn(f64) -> f64| {
            let to = if end { 20.0 } else { 600.0 };
            let lo = seg("lo", &[[-600.0, 0.0], [to, 0.0]], Some(if end { (300.0 / 620.0, 1.0) } else { (0.25, 0.75) }));
            let mut up = seg("up", &[[0.0, -400.0], [0.0, 400.0]], Some((0.05, 0.95)));
            up.level = vec![(0.05, 0.95, 2.0)];
            let net = crate::net::build(&crate::io::Place { segs: vec![lo, up], ..Default::default() }, &[0, 1]);
            store_clear();
            let g = |p: &[P2]| -> Vec<f64> { vec![14.0; p.len()] };
            let obs = |runs: &[ObsRun]| -> Vec<Vec<f64>> {
                runs.iter().map(|r| r.pts.iter().map(|q| {
                    if r.level > 1.5 { top } else if absf(q[0]) < 25.0 { seen(q[0]) } else if end { 24.0 + slope * q[0] } else { own(q[0]) }
                }).collect()).collect()
            };
            let pr = solve_obs(&net, &g, Some(&obs), None, None);
            let si = net.strokes.iter().position(|st| absf(st.line.at(1.0).0[1]) < 1.0).unwrap();
            let (s, _) = net.strokes[si].line.project([0.0, 0.0], 0.0, net.strokes[si].len());
            pr.at(si, s)
        };
        let solve_with = |end: bool, slope: f64, seen: &dyn Fn(f64) -> f64| solve_over(35.0, end, slope, seen);
        let gap = solve_with(false, 0.0, &|_| f64::NAN);
        let z = solve_with(false, 0.0, &own);
        assert!(absf(z - 24.0) < 0.25 && z > gap + 0.1, "{z} {gap}");
        for other in [35.0, 30.0, 27.0] {
            assert!(absf(solve_with(false, 0.0, &|_| other) - gap) < 1e-9, "{other}");
        }
        // (the upper deck measured too near over it: the two are one surface there, whose height it is stays open)
        assert!(absf(solve_over(26.0, false, 0.0, &own) - solve_over(26.0, false, 0.0, &|_| f64::NAN)) < 1e-9);
        // (readings that jump up and down about the line)
        let z = solve_with(false, 0.0, &|x| own(x) + if (x / 5.0).round() as i64 % 2 == 0 { 0.8 } else { -0.8 });
        assert!(absf(z - gap) < 1e-9, "{z} {gap}");
        let z = solve_with(true, 0.05, &|x| 24.0 + 0.05 * x);
        assert!(absf(z - 24.0) < 0.25, "{z}");
        let (gap, z) = (solve_with(true, 0.05, &|_| f64::NAN), solve_with(true, 0.05, &|_| 27.0));
        assert!(absf(z - gap) < 1e-9, "{z} {gap}");
    }

    /// Three decks over each other at one place, the survey sees the top one there: neither the middle one nor the lowest is
    /// taken up to it, nor the lowest to the middle one's height, which the survey sees beside the top one.
    #[test]
    fn the_lowest_of_three_decks_takes_no_other_ones_height() {
        let solve3 = |seen: &dyn Fn(f64) -> f64| {
            let lo = seg("lo", &[[-600.0, 0.0], [600.0, 0.0]], Some((0.25, 0.75)));
            let mut mid = seg("mid", &[[0.0, -400.0], [0.0, 400.0]], Some((0.05, 0.95)));
            mid.level = vec![(0.05, 0.95, 2.0)];
            let mut top = seg("top", &[[-300.0, -300.0], [300.0, 300.0]], Some((0.05, 0.95)));
            top.level = vec![(0.05, 0.95, 3.0)];
            let net = crate::net::build(&crate::io::Place { segs: vec![lo, mid, top], ..Default::default() }, &[0, 1, 2]);
            store_clear();
            let g = |p: &[P2]| -> Vec<f64> { vec![14.0; p.len()] };
            let obs = |runs: &[ObsRun]| -> Vec<Vec<f64>> {
                runs.iter().map(|r| r.pts.iter().map(|q| {
                    let under = absf(q[0]) < 25.0 && absf(q[1]) < 25.0;
                    if r.level > 2.5 { 38.0 } else if r.level > 1.5 { if under { 38.0 } else { 31.0 } } else if under { seen(q[0]) } else { 24.0 }
                }).collect()).collect()
            };
            let pr = solve_obs(&net, &g, Some(&obs), None, None);
            let at = |d: P2| {
                let si = net.strokes.iter().position(|st| absf(crate::geom::cross(st.line.at(1.0).1, d)) < 0.01).unwrap();
                let (s, _) = net.strokes[si].line.project([0.0, 0.0], 0.0, net.strokes[si].len());
                pr.at(si, s)
            };
            (at([1.0, 0.0]), at([0.0, 1.0]))
        };
        let (lo, mid) = solve3(&|_| f64::NAN);
        assert!(lo < 25.0 && mid < 33.0, "{lo} {mid}");
        for other in [31.0, 38.0] {
            let (l, m) = solve3(&|_| other);
            assert!(absf(l - lo) < 1e-9 && absf(m - mid) < 1e-9, "{other}: {l} {m} for {lo} {mid}");
        }
        let (l, _) = solve3(&|_| 24.0);
        assert!(absf(l - 24.0) < 0.25, "{l}");
    }

    /// Towards a road's end under another deck there is one side to lead from: many small steps, each one allowed, are no
    /// way up to the other deck, from either side.
    #[test]
    fn many_allowed_steps_do_not_lead_to_another_deck() {
        let (h, grade, n) = (5.0, 0.06, 7usize);
        let g = grade + CAP_GRADE_OVER;
        let line = |rise: f64| -> Vec<f64> { (0..n).map(|k| 20.0 + rise * k as f64).collect() };
        let clear = |all: &[f64]| -> Vec<f64> { (0..n).map(|k| if k == 0 { all[0] } else { f64::NAN }).collect() };
        let back = |v: &[f64]| -> Vec<f64> { v.iter().rev().copied().collect() };
        for (rise, own) in [(g * h, true), (g * h + 0.9 * OWN_STEP_M, false)] {
            let all = line(rise);
            let ob = clear(&all);
            assert!(own_under(&ob, &all, 1, h, grade));
            assert_eq!(own_under(&ob, &all, n - 1, h, grade), own, "{rise}");
            assert_eq!(own_under(&back(&ob), &back(&all), 0, h, grade), own, "{rise} the other way");
        }
    }

    /// A bridge to the road's very end is asked for its height at the last station too, whatever the road's length.
    #[test]
    fn a_bridge_is_measured_to_the_roads_end() {
        for n in 0..80 {
            let len = 300.0 + 1.37 * n as f64;
            let place = crate::io::Place { segs: vec![seg("p", &[[0.0, 0.0], [len * 0.8, len * 0.6]], Some((0.4, 1.0)))], ..Default::default() };
            let net = crate::net::build(&place, &[0]);
            store_clear();
            let far = std::cell::Cell::new(0.0f64);
            let obs = |runs: &[ObsRun]| -> Vec<Vec<f64>> {
                runs.iter().map(|r| r.pts.iter().map(|q| { far.set(far.get().max((q[0] * q[0] + q[1] * q[1]).sqrt())); 20.0 }).collect()).collect()
            };
            solve_obs(&net, &|p: &[P2]| vec![14.0; p.len()], Some(&obs), None, None);
            assert!(far.get() > len - 1e-6, "{len}: {}", far.get());
        }
    }

    /// (QP 12) A bridge measured well over its own ground along part of it stood when the survey was flown, whatever the
    /// ground at one end of it (GitHub #1782); one lying on its ground all along did not (GitHub #1736).
    #[test]
    fn a_survey_that_saw_the_bridge_stand() {
        let ob = [187.0, 187.0, 187.0, 186.8, 186.6, f64::NAN];
        assert!((seen_share(&ob, &[187.0, 186.9, 180.0, 179.0, 179.0, 179.0], 5.0, 0.0, 25.0) - 0.6).abs() < 1e-12);
        assert_eq!(seen_share(&ob, &[186.9, 187.1, 186.5, 186.8, 186.0, 179.0], 5.0, 0.0, 25.0), 0.0);
        assert_eq!(seen_share(&ob, &[179.0; 6], 5.0, 24.0, 30.0), 0.0, "not measured there");
    }

    /// (QP 14, #866) finish() ends at the least of the objective from wherever the rounds leave it: every limit that pulls
    /// is short of its bound there and the slopes balance. A chain of 60 heights with limits across it in both ways,
    /// started where they were all held; no other point near by costs less.
    #[test]
    fn the_solver_ends_at_the_least_of_the_objective() {
        let n = 60;
        let mut seed = 7u64;
        let mut rnd = || { seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407); ((seed >> 33) % 2001) as f64 / 1000.0 - 1.0 };
        for _ in 0..20 {
            let mut qp = Qp { n, trip: Vec::new(), rhs: vec![0.0; n], cons: Vec::new(), guess: vec![0.0; n] };
            let mut own = Vec::new();
            for i in 0..n { let (f, r) = (mklin(&[(i, 1.0)]), 3.0 * rnd()); own.push((f.clone(), r, 1.0)); add_sq(&mut qp.trip, &mut qp.rhs, &f, r, 1.0); }
            for i in 1..n - 1 { let f = mklin(&[(i - 1, 1.0), (i, -2.0), (i + 1, 1.0)]); own.push((f.clone(), 0.0, 5.0)); add_sq(&mut qp.trip, &mut qp.rhs, &f, 0.0, 5.0); }
            for i in 0..n - 1 { for ge in [true, false] { qp.cons.push(Ineq { f: mklin(&[(i + 1, 1.0), (i, -1.0)]), bound: if ge { -0.2 } else { 0.2 }, ge, w: 1e5, kind: 1, orig: f64::NAN }); } }
            for i in 0..n / 2 { qp.cons.push(Ineq { f: mklin(&[(i, 1.0), (n - 1 - i, -1.0)]), bound: 2.0 * rnd(), ge: i % 2 == 0, w: 1e6, kind: 4, orig: f64::NAN }); }
            let cost = |z: &[f64]| own.iter().map(|(f, r, w)| { let d = f.val(z) - r; w * d * d }).sum::<f64>()
                + qp.cons.iter().map(|c| { let v = c.f.val(z); let s = if c.ge { c.bound - v } else { v - c.bound }; if s > 0.0 { c.w * s * s } else { 0.0 } }).sum::<f64>();
            let pos: Vec<usize> = (0..n).collect();
            let mut z: Vec<f64> = (0..n).map(|_| 5.0 * rnd()).collect();
            let rounds = qp.finish(&Sym::new(&pos, &qp.trip, &qp.rhs), &mut z, &mut ProfStats::default());
            assert!(rounds < FINISH_ROUNDS, "{rounds}");
            let least = cost(&z);
            for i in 0..n { for d in [-1e-3, 1e-3] { let mut y = z.clone(); y[i] += d; assert!(cost(&y) > least, "{i}"); } }
            store_clear();
            let (y, _) = qp.solve(&mut ProfStats::default());
            assert!(cost(&y) < least + 0.05 * least.max(1.0), "solve(): {} against {least}", cost(&y));
        }
    }

    /// (QP 12) A bridge mapped to end down the side of the cutting it crosses (GitHub #1670): the road at its end is
    /// level with the slope's top, up to 8 m over the ground there; on level ground nothing moves.
    #[test]
    fn a_deck_ends_level_with_the_cuttings_top() {
        let place = crate::io::Place { segs: vec![seg("p", &[[-600.0, 0.0], [600.0, 0.0]], Some((0.48, 0.52)))], ..Default::default() };
        let net = crate::net::build(&place, &[0]);
        store_clear();
        // (the bridge ends at +-24 m, the slopes run from there to +-40 m)
        let g = |p: &[P2]| -> Vec<f64> { p.iter().map(|q| 115.5 + 8.0 * clampf((absf(q[0]) - 24.0) / 16.0, 0.0, 1.0)).collect() };
        let pr = solve(&net, &g, None);
        for x in [-30.0, -24.0, 0.0, 24.0, 30.0] {
            let (s, _) = net.strokes[0].line.project([x, 0.0], 0.0, net.strokes[0].len());
            assert!(absf(pr.at(0, s) - 123.5) < 0.6, "{x}: {}", pr.at(0, s));
        }
        let mut flat = vec![100.0; pr.g[0].len()];
        level_banks(&net.strokes[0], pr.h[0], &mut flat);
        assert!(flat.iter().all(|&z| z == 100.0));
    }

    /// A tram line's bridge that ends on a hillside climbing on and on keeps its ground, wherever the stations fall; down
    /// a cutting's side whose top is seen it is level with that top.
    #[test]
    fn a_tram_bridge_on_a_hillside_keeps_its_ground() {
        for i in 0..20 {
            let to = 0.52 + 0.25 * i as f64 / 1200.0;
            let place = crate::io::Place { segs: vec![seg("p", &[[-600.0, 0.0], [600.0, 0.0]], Some((0.48, to)))], ..Default::default() };
            let mut net = crate::net::build(&place, &[0]);
            net.strokes[0].cls_s = "busway".into();
            let st = &net.strokes[0];
            let end = st.sup.iter().find(|u| u.kind == SUP_STRUCT).unwrap().s1;
            let h = 5.0;
            for (flat, grade, up, rise) in [(8.0, 0.18, 1e9, 0.0), (6.0, 0.20, 1e9, 0.0), (0.0, 0.17, 40.0, 6.8), (8.0, 0.22, 27.0, 4.18)] {
                let ground: Vec<f64> = (0..=(st.len() / h) as usize).map(|k| {
                    let x = k as f64 * h - end;
                    100.0 + grade * (if x < up { x } else { up } - flat).max(0.0)
                }).collect();
                let mut got = ground.clone();
                level_banks(st, h, &mut got);
                let k = (end / h).floor() as usize + 1;
                if rise == 0.0 { assert_eq!(got, ground, "{flat} {grade} from {i}"); }
                else { assert!(absf(got[k] - 100.0 - rise) <= crate::banks::NEAR_M + 1e-9, "{flat} {grade} from {i}: {}", got[k]); }
            }
        }
    }

    /// (M5) Twin decks side by side take one height: two one-way viaducts 9 m apart over ground that differs by 3 m
    /// between them come out within a few cm of each other; 40 m apart, they keep their own profiles.
    #[test]
    fn twin_decks_take_one_height() {
        let solve_pair = |dy: f64| {
            let place = crate::io::Place { segs: vec![seg("p", &[[-600.0, dy], [600.0, dy]], Some((0.3, 0.7))),
                                                     seg("q", &[[600.0, -dy], [-600.0, -dy]], Some((0.3, 0.7)))], ..Default::default() };
            let net = crate::net::build(&place, &[0, 1]);
            store_clear();
            let g = |p: &[P2]| -> Vec<f64> { p.iter().map(|q| if q[1] > 0.0 { 13.0 } else { 10.0 } + 0.002 * q[0]).collect() };
            let pr = solve(&net, &g, None);
            let at = |y: f64| -> f64 {
                let si = (0..net.strokes.len()).find(|&si| (net.strokes[si].line.at(0.0).0[1] - y).abs() < 0.5).unwrap();
                let (s, _) = net.strokes[si].line.project([0.0, y], 0.0, net.strokes[si].len());
                pr.at(si, s)
            };
            (at(dy), at(-dy), twin_pairs(&net, &pr.h, &pr.z.iter().map(|z| z.len()).collect::<Vec<_>>(), &|_| true).len())
        };
        let (a, b, n) = solve_pair(4.5);
        assert!(n > 10, "{n} twin knots");
        assert!(absf(a - b) < 0.05, "{a} {b}");
        let (a, b, n) = solve_pair(20.0);
        assert_eq!(n, 0);
        assert!(absf(a - b) > 1.0, "{a} {b}");
    }

    /// Twin decks measured at two heights keep them, whichever of the two the pairs are taken from and in both
    /// directions: where one's measurements begin some metres after the other's (the pair there was held together, a ramp
    /// 1.4 m over its measurement), or are missing on one or both under a bridge over them. One stray measurement beside
    /// such a gap parts no level pair.
    #[test]
    fn twins_measured_apart_are_not_held_where_measurements_are_missing() {
        // (one deck measured at 20 m, the one beside it at `other`, each where its own `has` says: both decks' heights by x)
        let heights = |p: &str, q: &str, back: bool, one: &dyn Fn(f64) -> f64, other: &dyn Fn(f64) -> f64| -> [Vec<(f64, f64)>; 4] {
            let qx = if back { [[600.0, -4.5], [-600.0, -4.5]] } else { [[-600.0, -4.5], [600.0, -4.5]] };
            let segs = vec![seg(p, &[[-600.0, 4.5], [600.0, 4.5]], Some((0.3, 0.7))), seg(q, &qx, Some((0.3, 0.7)))];
            let g = |p: &[P2]| -> Vec<f64> { vec![14.0; p.len()] };
            let obs = |runs: &[ObsRun]| -> Vec<Vec<f64>> {
                runs.iter().map(|r| r.pts.iter().map(|w| if w[1] > 0.0 { one(w[0]) } else { other(w[0]) }).collect()).collect()
            };
            let of = |segs: Vec<crate::io::Seg>, up: bool| -> Vec<(f64, f64)> {
                let k: Vec<usize> = (0..segs.len()).collect();
                let net = crate::net::build(&crate::io::Place { segs, ..Default::default() }, &k);
                store_clear();
                let pr = solve_obs(&net, &g, Some(&obs), None, None);
                let si = (0..net.strokes.len()).find(|&si| (net.strokes[si].line.at(0.0).0[1] > 0.0) == up).unwrap();
                let l = net.strokes[si].len();
                pr.z[si].iter().enumerate().map(|(i, &z)| (net.strokes[si].line.at((i as f64 * pr.h[si]).min(l)).0[0], z)).collect()
            };
            // (each deck beside the other, and built alone: what its own measurements give)
            [of(segs.clone(), true), of(segs.clone(), false), of(vec![segs[0].clone()], true), of(vec![segs[1].clone()], false)]
        };
        let most = |got: &[(f64, f64)], want: &[(f64, f64)]| got.iter().zip(want).fold(0.0f64, |m, (v, w)| m.max(absf(v.1 - w.1)));
        let gap = |z: f64, a: f64, b: f64| move |x: f64| if x > a && x < b { f64::NAN } else { z };
        for (p, q) in [("p", "q"), ("q", "p")] {
            for back in [true, false] {
                for from in [-236.0, -232.0, -228.0, -215.0] {
                    let [u, v, lu, lv] = heights(p, q, back, &|_| 20.0, &gap(22.2, -1e9, from));
                    assert!(most(&u, &lu) < 0.05 && most(&v, &lv) < 0.05, "{p} {q} {back} from {from}: {} {}", most(&u, &lu), most(&v, &lv));
                }
                for w in [25.0, 40.0, 55.0] {
                    for one in [20.0, f64::NAN] {
                        let [u, v, lu, lv] = heights(p, q, back, &|x| if absf(x) < w { one } else { 20.0 }, &gap(22.2, -w, w));
                        assert!(most(&u, &lu) < 0.05 && most(&v, &lv) < 0.05, "{p} {q} {back} gap {w} {one}: {} {}", most(&u, &lu), most(&v, &lv));
                    }
                }
                // (level twins, one stray reading at the gap's edge: the two stay together in the gap)
                let [u, v, ..] = heights(p, q, back, &|_| 20.0, &|x| if absf(x) < 25.0 { f64::NAN } else if x >= 25.0 && x < 30.0 { 21.0 } else { 20.0 });
                // (the decks' difference at one place, all along the gap: nearest the stray one knot of each would part them)
                let at = |w: &[(f64, f64)], x: f64| w.iter().min_by(|a, b| absf(a.0 - x).total_cmp(&absf(b.0 - x))).unwrap().1;
                let apart = (-22..=22).fold(0.0f64, |m, x| m.max(absf(at(&u, x as f64) - at(&v, x as f64))));
                assert!(apart < 0.02, "{p} {q} {back} stray: {apart}");
            }
        }
    }

    /// (#1785) A motorway on level ground keeps its height where a ramp comes down to it from a bridge just before its
    /// nose, with hardly the length to: past the nose the ramp's own curves do not count (Chicago's Kennedy Expressway).
    #[test]
    fn a_ramp_coming_down_to_its_nose_does_not_lift_the_motorway() {
        let mut a = seg("a", &[[-600.0, 0.0], [0.0, 0.0]], None);
        let mut b = seg("b", &[[0.0, 0.0], [600.0, 0.0]], None);
        // (its bridge over the street q ends 40 m before its edge meets the motorway's)
        let mut r = seg("r", &[[-420.0, 90.0], [-160.0, 28.0], [-60.0, 7.0], [0.0, 0.0]], Some((0.55, 0.72)));
        for (s, lanes) in [(&mut a, 3), (&mut b, 4), (&mut r, 1)] {
            s.cls_s = "motorway".into(); s.cls = 1; s.lanes = lanes; s.kmh = 100.0; s.dir = 1;
            s.pave = 4.0 * lanes as f64 + 2.0; s.drive = 3.6 * lanes as f64;
        }
        r.link = true;
        a.cons = vec![("m".into(), 1)]; b.cons = vec![("m".into(), 0)]; r.cons = vec![("m".into(), 3)];
        let q = seg("q", &[[-150.0, 15.0], [-150.0, 400.0]], None);
        let mut net = crate::net::build(&crate::io::Place { segs: vec![a, b, r, q], ..Default::default() }, &[0, 1, 2, 3]);
        crate::part::layout(&mut net);       // (the ramp's nose)
        store_clear();
        let pr = solve(&net, &|p: &[P2]| vec![10.0; p.len()], None);
        let ramp = net.strokes.iter().position(|s| s.snap0.is_some() || s.snap1.is_some()).expect("the ramp has its nose on the motorway");
        let up = |si: usize| pr.z[si].iter().fold(f64::NEG_INFINITY, |m, &z| m.max(z));
        assert!(up(ramp) > 15.0, "{}", up(ramp));
        let main: Vec<f64> = (0..net.strokes.len()).filter(|&si| si != ramp && net.strokes[si].cls == 1).map(up).collect();
        assert!(!main.is_empty() && main.iter().all(|&z| z < 10.7), "{main:?}");      // (12.7 with the ramp's limits in full)
    }

    /// (QP 8) A short deck over a wide road holds its floor over the whole crossed face, not only over the lower
    /// road's centreline: a 72 m deck over a 4-lane motorway on flat ground stands at least the floor over the lower
    /// road at both of its edges (the deck fell away from a point floor in a tent, 1.6 m short at the shoulders, tq238).
    #[test]
    fn a_deck_holds_its_floor_over_the_whole_crossed_face() {
        let mut lo = seg("q", &[[0.0, -600.0], [0.0, 600.0]], None);
        lo.cls_s = "motorway".into(); lo.cls = 1; lo.lanes = 4; lo.pave = 16.0; lo.drive = 14.0; lo.kmh = 110.0;
        let place = crate::io::Place { segs: vec![seg("p", &[[-600.0, 0.0], [600.0, 0.0]], Some((0.47, 0.53))), lo], ..Default::default() };
        let net = crate::net::build(&place, &[0, 1]);
        store_clear();
        let g = |p: &[P2]| -> Vec<f64> { vec![10.0; p.len()] };
        let pr = solve(&net, &g, None);
        assert_eq!(net.crossings.len(), 1);
        let cr = &net.crossings[0];
        let up = cr.upper;
        let lo = if up == cr.a { cr.b } else { cr.a };
        let (sl, _) = net.strokes[lo].line.project([0.0, 0.0], 0.0, net.strokes[lo].len());
        let mut off = Vec::new();
        net.strokes[lo].offsets(sl, &mut off);
        let hl = off[0].max(-off[off.len() - 1]);
        assert!(hl > 6.0, "{hl}");
        let z_lo = pr.at(lo, sl);
        for x in [-hl, 0.0, hl] {
            let (su, _) = net.strokes[up].line.project([x, 0.0], 0.0, net.strokes[up].len());
            let z = pr.at(up, su);
            assert!(z - z_lo >= cr.floor - 0.06, "x {x}: {z} over {z_lo}, floor {}", cr.floor);
        }
    }

    /// (QP 9) The face floors pair matching points: a step t along one road is t c along the other; a pair cut by a
    /// section's end keeps matching points.
    #[test]
    fn face_pairs_match_the_point_under_the_deck() {
        let far = (-1e9, 1e9);
        let p = face_pairs(100.0, 50.0, 20.0, 10.0, -0.5, far, far);
        assert_eq!(p, [(80.0, 60.0), (120.0, 40.0), (105.0, 40.0), (95.0, 60.0)]);
        // square on: the other road's crossing station (QP 8's pairs)
        let p = face_pairs(100.0, 50.0, 20.0, 10.0, 0.0, far, far);
        assert_eq!(p, [(80.0, 50.0), (120.0, 50.0), (100.0, 40.0), (100.0, 60.0)]);
        // the upper's section ends 8 m on, the lower's 5 m back: the steps are cut, the points still match
        let p = face_pairs(100.0, 50.0, 20.0, 10.0, 0.5, (0.0, 108.0), (45.0, 1e9));
        assert_eq!(p, [(90.0, 45.0), (108.0, 54.0), (97.5, 45.0), (105.0, 60.0)]);
    }

    /// (QP 9) A deck crossing a graded road at a skew keeps its floor over the road's point UNDER each face edge, and is
    /// not held up over the wrong one: a 72 m deck 30 degrees off a 4-lane motorway climbing at 3 %. The lower road under
    /// the deck's point 20 m from the crossing lies 17 m along it from the crossing, 0.52 m lower on the downhill side:
    /// QP 8 held the deck there over the crossing's own height (0.5 m too high: the deck off its road's slope, a steeper
    /// approach) (tq238 F1).
    #[test]
    fn a_skewed_deck_over_a_graded_road_holds_its_floor_over_the_point_under_it() {
        let mut lo = seg("q", &[[0.0, -600.0], [0.0, 600.0]], None);
        lo.cls_s = "motorway".into(); lo.cls = 1; lo.lanes = 4; lo.pave = 16.0; lo.drive = 14.0; lo.kmh = 110.0;
        let (sx, cx) = (0.5, 0.8660254037844386);
        let place = crate::io::Place { segs: vec![seg("p", &[[-600.0 * sx, -600.0 * cx], [600.0 * sx, 600.0 * cx]], Some((0.47, 0.53))), lo], ..Default::default() };
        let net = crate::net::build(&place, &[0, 1]);
        store_clear();
        // (the ground climbs along the lower road only)
        let g = |p: &[P2]| -> Vec<f64> { p.iter().map(|q| 30.0 + 0.03 * q[1]).collect() };
        let pr = solve(&net, &g, None);
        // (a skewed crossing has along floors beside its own)
        assert_eq!(net.crossings.iter().filter(|c| !c.along).count(), 1);
        let cr = net.crossings.iter().find(|c| !c.along).unwrap();
        let (up, us, lo, ls) = if cr.upper == cr.a { (cr.a, cr.sa, cr.b, cr.sb) } else { (cr.b, cr.sb, cr.a, cr.sa) };
        let (du, _dl, c) = face_reach(&net, up, us, lo, ls);
        assert!(absf(absf(c) - cx) < 1e-6 && du > 15.0, "{c} {du}");
        // (QP 8: 7.675 downhill, 7.154 uphill of a floor of 7.2; QP 9: 7.200 and 7.277; the deck's crown is over the centre)
        let (mut lo_gap, mut hi_gap) = (f64::INFINITY, f64::NEG_INFINITY);
        for t in [-du, 0.0, du] {
            let gap = pr.at(up, us + t) - pr.at(lo, ls + t * c);
            if gap < lo_gap { lo_gap = gap; }
            if t != 0.0 && gap > hi_gap { hi_gap = gap; }
        }
        assert!(lo_gap >= cr.floor - 0.02, "short of its floor: {lo_gap} of {}", cr.floor);
        assert!(hi_gap <= cr.floor + 0.25, "a face edge held over the wrong point: {hi_gap} over a floor of {}", cr.floor);
    }

    /// (QP 10, R1) A street crossing 15 m from a deck's free mapped end on level ground is at the deck's LANDING: the
    /// deck can stand at most its class grade x 15 m (1.5 m) over the street there and still meet the ground at its end,
    /// so the street is not dug for the floor (QP 9 dug it 2.5 m here, to DIG_MAX at jfx: a 5 m pit); the deck takes it.
    #[test]
    fn a_street_at_a_decks_landing_is_not_dug() {
        // (the deck from x -50 to its free end at x 15; the street at x 0)
        let place = crate::io::Place { segs: vec![seg("p", &[[-600.0, 0.0], [600.0, 0.0]], Some((550.0 / 1200.0, 615.0 / 1200.0))),
                                                 seg("q", &[[0.0, -600.0], [0.0, 600.0]], None)], ..Default::default() };
        let net = crate::net::build(&place, &[0, 1]);
        store_clear();
        let g = |p: &[P2]| -> Vec<f64> { vec![10.0; p.len()] };
        let pr = solve(&net, &g, None);
        let cr = net.crossings.iter().find(|c| !c.along).unwrap();
        let lo = if cr.upper == cr.a { cr.b } else { cr.a };
        let (sl, _) = net.strokes[lo].line.project([0.0, 0.0], 0.0, net.strokes[lo].len());
        for d in [-6.0, 0.0, 6.0] {
            let z = pr.at(lo, sl + d);
            assert!(absf(z - 10.0) <= 0.1, "the street dug at its crossing {d}: {z}");
        }
        // (the floor is the deck's: met by lifting it and its approach past the mapped end, or relaxed where out of reach)
        let (su, _) = net.strokes[cr.upper].line.project([0.0, 0.0], 0.0, net.strokes[cr.upper].len());
        let gap = pr.at(cr.upper, su) - pr.at(lo, sl);
        assert!(gap >= cr.floor - 0.06 || pr.stats.floors_relaxed >= 1, "{gap} of {}: {:?}", cr.floor, pr.stats);
    }

    /// (QP 10, R1) The dig credited to a floor by the opening the deck can give from its free ends: none where it opens
    /// at most OPEN_MIN over the lower road's ground, all of DIG_MAX from the floor on, linear between; an underpass 120 m
    /// from a deck's end keeps its whole dig, and an end the structure goes on past is no landing.
    #[test]
    fn an_underpass_away_from_the_end_keeps_its_dig() {
        assert_eq!(landing_ramp(1.0, 7.0), 0.0);
        assert_eq!(landing_ramp(OPEN_MIN, 7.0), 0.0);
        assert_eq!(landing_ramp(7.0, 7.0), 1.0);
        assert_eq!(landing_ramp(9.0, 7.0), 1.0);
        assert!(absf(landing_ramp(4.75, 7.0) - 0.5) < 1e-12);
        assert_eq!(landing_ramp(2.0, 2.0), 0.0);       // (a floor at or under OPEN_MIN: the opening alone decides)
        assert_eq!(landing_ramp(2.6, 2.0), 1.0);
        let dig_at = |x_end: f64, x_lo: f64| {
            let place = crate::io::Place { segs: vec![seg("p", &[[-600.0, 0.0], [600.0, 0.0]], Some((300.0 / 1200.0, (600.0 + x_end) / 1200.0))),
                                                     seg("q", &[[x_lo, -600.0], [x_lo, 600.0]], None)], ..Default::default() };
            let net = crate::net::build(&place, &[0, 1]);
            let (h, nk, _) = knot_points(&net, None);
            let g: Vec<Vec<f64>> = nk.iter().map(|&m| vec![10.0; m]).collect();
            let cont = struct_cont(&net);
            let cr = net.crossings.iter().find(|c| !c.along).unwrap();
            let (up, us, lo, ls) = if cr.upper == cr.a { (cr.a, cr.sa, cr.b, cr.sb) } else { (cr.b, cr.sb, cr.a, cr.sa) };
            landing_dig(&net, &g, &h, &cont, up, us, lo, ls, cr.floor).0
        };
        assert_eq!(dig_at(120.0, 0.0), DIG_MAX);
        assert_eq!(dig_at(15.0, 0.0), 0.0);
        let mid = dig_at(40.0, 0.0);        // (open 4 m: part of the dig)
        assert!(mid > 0.0 && mid < DIG_MAX, "{mid}");
    }

    /// (QP 10, R1, Codex r252r P2) At a skewed crossing the face reaches nearer the deck's free end than the centre:
    /// the centre credited the whole dig, a face knot only part of it, keeps its own tighter bound (690 bounded the
    /// knots only when the centre's credit was short, so that knot could dig the generic 5 m the face floor did not
    /// credit).
    #[test]
    fn a_face_knot_in_the_landing_is_bounded_though_the_centre_is_not() {
        let (sx, cx) = (0.5, 0.8660254037844386);
        let bounds_at = |x_end: f64| {
            let place = crate::io::Place { segs: vec![seg("p", &[[-600.0 * sx, -600.0 * cx], [600.0 * sx, 600.0 * cx]], Some((300.0 / 1200.0, (600.0 + x_end) / 1200.0))),
                                                     seg("q", &[[0.0, -600.0], [0.0, 600.0]], None)], ..Default::default() };
            let net = crate::net::build(&place, &[0, 1]);
            let (h, nk, _) = knot_points(&net, None);
            let g: Vec<Vec<f64>> = nk.iter().map(|&m| vec![10.0; m]).collect();
            let cont = struct_cont(&net);
            let cr = net.crossings.iter().find(|c| !c.along).unwrap();
            let (up, us, lo, ls) = if cr.upper == cr.a { (cr.a, cr.sa, cr.b, cr.sb) } else { (cr.b, cr.sb, cr.a, cr.sa) };
            let centre = landing_dig(&net, &g, &h, &cont, up, us, lo, ls, cr.floor).0;
            let got = landing_knot_bounds(&net, &g, &h, &cont, up, us, lo, ls, cr.floor, 0, nk[lo] - 1);
            (centre, got)
        };
        let mut seen = false;
        for k in 0..200 {
            let x_end = 20.0 + k as f64;
            let (centre, got) = bounds_at(x_end);
            if centre == DIG_MAX && !got.is_empty() {
                assert!(got.iter().all(|&(_, b)| b > 10.0 - DIG_MAX && b <= 10.0), "{x_end}: {got:?}");
                seen = true;
            }
        }
        // (and some deck end has the centre credited in full with a face knot short of it)
        assert!(seen, "no deck end gave a face knot a tighter bound than its centre");
        // (a deck end far off: every knot credited in full, no bound)
        assert!(bounds_at(400.0).1.is_empty());
    }

    /// (QP 15) A junction inside tunnels is not held at the hill over it: a road that leaves the tunnel onto a bridge 12 m from
    /// a service tunnel's junction comes out at the mouth, not 10 m over it (Fort Pitt, GitHub #1457).
    #[test]
    fn a_junction_inside_tunnels_is_not_at_the_hill_over_it() {
        let mut west = seg("w", &[[-60.0, -200.0], [0.0, 0.0]], None);
        let mut east = seg("e", &[[0.0, 0.0], [400.0, 0.0]], Some((0.03, 0.5)));
        let mut side = seg("s", &[[0.0, 0.0], [0.0, 200.0]], None);
        for (s, t, k) in [(&mut west, (0.93, 0.9999), 1usize), (&mut east, (0.0, 0.03), 0), (&mut side, (0.0, 0.1), 0)] {
            s.tunnel = vec![t];
            s.level.push((t.0, t.1, -1.0));
            s.cons = vec![("n".to_string(), k)];
        }
        let place = crate::io::Place { segs: vec![west, east, side], ..Default::default() };
        let net = crate::net::build(&place, &[0, 1, 2]);
        let hill = |p: &[P2]| -> Vec<f64> { p.iter().map(|q| 10.0 + 30.0 * (1.0 - norm(*q) / 14.0).max(0.0)).collect() };
        let got = solve(&net, &hill, None);
        let mut seen = 0;
        assert!(net.strokes.iter().any(|st| st.parts.len() == 1 && (norm(st.line.at(0.0).0) < 1e-6 || norm(st.line.at(st.len()).0) < 1e-6)));
        for (si, st) in net.strokes.iter().enumerate() {
            for (i, &v) in got.z[si].iter().enumerate() {
                let (p, _) = st.line.at(i as f64 * got.h[si]);
                if p[0] > 12.0 && p[0] < 30.0 && absf(p[1]) < 1.0 { assert!(absf(v - 10.0) < 1.0 && absf(got.tier_a[si][i] - 10.0) < 1.0, "{} m from the mouth's ground at {:?}", v - 10.0, p); seen += 1; }
            }
        }
        assert!(seen > 0);
    }

    /// (QP 17) A street under a bridge is dug for the deck's floor on high ground, never under SEA_KEEP by the sea (Bal
    /// Harbour's, 1 m up, dug to -1.0 m and flooded), not at all on ground lower than that; behind dikes as on high ground.
    #[test]
    fn an_underpass_is_not_dug_under_the_sea() {
        let place = crate::io::Place { segs: vec![seg("p", &[[-600.0, 0.0], [600.0, 0.0]], Some((520.0 / 1200.0, 680.0 / 1200.0))),
                                                 seg("q", &[[0.0, -600.0], [0.0, 600.0]], None)], ..Default::default() };
        let net = crate::net::build(&place, &[0, 1]);
        let low = |ground: f64| {
            let pr = solve(&net, &|pts: &[P2]| vec![ground; pts.len()], None);
            let cr = net.crossings.iter().find(|c| !c.along).unwrap();
            let lo = if cr.upper == cr.a { cr.b } else { cr.a };
            let (s, _) = net.strokes[lo].line.project([0.0, 0.0], 0.0, net.strokes[lo].len());
            (0..81).map(|k| pr.at(lo, s - 40.0 + k as f64)).fold(f64::INFINITY, f64::min)
        };
        let high = low(20.0) - 20.0;
        assert!(high < -1.0, "the street is dug on high ground: {high}");
        assert!(low(1.0) >= SEA_KEEP - 0.02, "{}", low(1.0));
        assert!(low(0.2) >= 0.2 - 0.02, "{}", low(0.2));
        assert!(absf(low(-3.0) + 3.0 - high) < 0.02, "a polder's: {}", low(-3.0));
        assert_eq!(off_sea(1.0, -4.0), SEA_KEEP);
        assert_eq!(off_sea(1.0, 0.8), 0.8);
        assert_eq!(off_sea(0.2, -4.0), 0.2);
        assert_eq!(off_sea(-3.0, -8.0), -8.0);
        assert!(off_sea(f64::NAN, -1.0) == -1.0);
    }

    /// (QP 17) A bumpy road by the sea with no bridge near it is smoothed as on high ground, not laid on its bumps.
    #[test]
    fn a_road_by_the_sea_is_smoothed_as_elsewhere() {
        let place = crate::io::Place { segs: vec![seg("p", &[[-600.0, 0.0], [600.0, 0.0]], None)], ..Default::default() };
        let net = crate::net::build(&place, &[0]);
        let over = |base: f64, amp: f64| -> Vec<f64> {
            let z = |x: f64| base + amp * ((((x / H_M).round() as i64) * 7919 + 13).rem_euclid(101) as f64 / 50.0 - 1.0);
            let pr = solve(&net, &|pts: &[P2]| pts.iter().map(|p| z(p[0])).collect(), None);
            (0..220).map(|k| pr.at(0, 50.0 + 5.0 * k as f64) - base).collect()
        };
        for amp in [0.1, 0.3] {
            let high = over(20.0, amp);
            for base in [1.0, 0.6, 0.3, 0.0, -0.5, -3.0] {
                let far = over(base, amp).iter().zip(&high).map(|(a, b)| absf(a - b)).fold(0.0, f64::max);
                assert!(far < 0.05, "ground {base}, bumps {amp}: {far}");
            }
        }
    }

    /// (QP 17) The way down to a tunnel by the sea is the one it has on high ground, not held over the sea to its mouth.
    #[test]
    fn a_tunnels_way_down_by_the_sea_is_as_elsewhere() {
        let mut p = seg("p", &[[-600.0, 0.0], [600.0, 0.0]], None);
        p.tunnel = vec![(0.35, 0.65)];
        p.level = vec![(0.35, 0.65, -1.0)];
        let place = crate::io::Place { segs: vec![p], ..Default::default() };
        let net = crate::net::build(&place, &[0]);
        let over = |base: f64| -> Vec<f64> {
            let pr = solve(&net, &|pts: &[P2]| vec![base; pts.len()], None);
            (0..240).map(|k| pr.at(0, 5.0 * k as f64) - base).collect()
        };
        let high = over(20.0);
        assert!(high.iter().take(84).copied().fold(0.0, f64::min) < -0.6, "the ramp goes down before the mouth");
        for base in [1.0, 0.2] {
            let far = over(base).iter().zip(&high).map(|(a, b)| absf(a - b)).fold(0.0, f64::max);
            assert!(far < 0.02, "ground {base}: {far}");
        }
    }

    /// (T1, Opts.tunnels) Twin tunnels side by side take one floor (their tubes overlapped where their floors parted,
    /// Moscow's Garden Ring); without the tunnel record they are not paired (dev as before).
    #[test]
    fn twin_tunnels_are_paired_only_with_the_record() {
        let pair = |tunnels: bool| {
            let mut a = seg("p", &[[-600.0, 4.5], [600.0, 4.5]], None);
            let mut b = seg("q", &[[600.0, -4.5], [-600.0, -4.5]], None);
            for s in [&mut a, &mut b] { s.tunnel = vec![(0.3, 0.7)]; s.level = vec![(0.3, 0.7, -1.0)]; }
            let place = crate::io::Place { segs: vec![a, b], ..Default::default() };
            let net = crate::net::build_opts(&place, &[0, 1], crate::net::Opts { tunnels, ..Default::default() });
            let (h, nk, _) = knot_points(&net, Some(&vec![false; net.strokes.len()]));
            twin_pairs(&net, &h, &nk, &|_| true).len()
        };
        assert!(pair(true) > 10);
        assert_eq!(pair(false), 0);
    }
}
