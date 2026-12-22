//! Road revamp v2 phase P3b (earthfast 521, BNE_ROADSHAPE=profile): the joint profile's approach ground into the graded
//! ground (server/grading.py's second stage, grading.PROFILE_PINS, _Planner.apply).
//!
//! profile_pin_field: per point, the change the joint solve made to the approach ground it lies on (roadshape._built's
//! pins: an approach member's knots, the solve's change dz there, its fade w along it (1 near its abutment, 0 at its
//! reach), its height today h, its road's half width), added to the first stage's graded height there:
//! - each member weighs a point by its distance d to the member's line (the foot clamped to the line: past its first
//!   knot, under the deck end, the distance grows from that knot): 1 within the half width, a smoothstep to 0 at
//!   half + taper (the plans' transition back to the ground, grading.T_MAX), times a height gate: 1 while the point's
//!   graded height is within gate0 of the member's height today at the foot, a smoothstep to 0 at gate1 (a road at
//!   another level beside or over the approach, a ramp's embankment, keeps its own ground), times its fade at the foot
//!   (another chain's approach faded out at this abutment gives way to this one's);
//! - the change at a point: (sum a^32 dz / sum a^32) x max w over the members, a a member's share: w with its distance
//!   weight a smoothstep from 1 on its line to 0 at half + taper (one member: w dz; twins side by side: their mean
//!   midway; on a member's line another whose half width covers it gives way; times its share along it, 1 at its
//!   abutment and less away from it: a ground road between two chains is each one's near its own abutment; 523),
//!   dz linear between the member's knots at the foot; nearest segment per member
//!   (ties: the lower segment). On the member's line, away from other members, the graded height today plus dz: the
//!   solve's height exactly.
//! Pure, basic IEEE operations and sqrt only (no FMA, no libm), fixed loop order: the same on every platform.
use numpy::{PyReadonlyArray1, PyReadonlyArray2};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

pub const PIN_PARAMS: usize = 3;
const FLAT_EDGE_M: f64 = 2.0;       // m past the road's edge its raised ground is back to the slope under it
const HOLD_EDGE_M: f64 = 1.5;       // m past a dug road's edge the ground of the road leading onto a deck over it is whole again
const HOLD_SIDE_M: f64 = 4.0;       // m past that road's own edge its ground is held no longer
const HOLD_LOW_M: [f64; 2] = [0.5, 1.5];    // m its own profile may lie under its ground: held in full / not (one that joins the dug road goes down with it)

pub struct Pin {
    pub xy: Vec<[f64; 2]>,
    pub dz: Vec<f64>,
    pub h: Vec<f64>,
    pub w: Vec<f64>,
    pub sh: Vec<f64>,       // (its share along it: 1 at its abutment, less away from it, 523)
    pub half: f64,
    pub flat: Vec<f64>,     // (per knot, or empty: 0) 1 where the ground takes the road's height over its whole width
    pub hold: Vec<f64>,     // (per knot, or empty: 0) 1 where the road runs onto its own deck: no other road's dig there
    pub lo: [f64; 2],
    pub hi: [f64; 2],
}

pub fn pin(xy: Vec<[f64; 2]>, dz: Vec<f64>, h: Vec<f64>, w: Vec<f64>, sh: Vec<f64>, half: f64) -> Pin {
    let mut lo = [f64::INFINITY; 2];
    let mut hi = [f64::NEG_INFINITY; 2];
    for p in &xy {
        for d in 0..2 {
            if p[d] < lo[d] {
                lo[d] = p[d];
            }
            if p[d] > hi[d] {
                hi[d] = p[d];
            }
        }
    }
    Pin { xy, dz, h, w, sh, half, flat: Vec::new(), hold: Vec::new(), lo, hi }
}

fn smooth(f: f64) -> f64 {
    let f = f.max(0.0).min(1.0);
    f * f * (3.0 - 2.0 * f)
}

/// How far (0 - 1) the ground at p is that of a road running onto its own deck (hold lines: dz their profile against
/// their ground). Beside the line only: past its end is the opening under the deck.
fn held(p: &[f64; 2], pins: &[Pin]) -> f64 {
    let mut keep = 0.0f64;
    for q in pins.iter().filter(|q| !q.hold.is_empty()) {
        let reach = q.half + HOLD_SIDE_M;
        if p[0] < q.lo[0] - reach || p[0] > q.hi[0] + reach || p[1] < q.lo[1] - reach || p[1] > q.hi[1] + reach {
            continue;
        }
        let last = q.xy.len().saturating_sub(2);
        let (mut best, mut k) = (f64::INFINITY, 0.0f64);
        for j in 0..q.xy.len().saturating_sub(1) {
            let (s0, s1) = (q.xy[j], q.xy[j + 1]);
            let (ex, ey) = (s1[0] - s0[0], s1[1] - s0[1]);
            let l2 = ex * ex + ey * ey;
            if !(l2 > 1e-12) {
                continue;
            }
            let t0 = ((p[0] - s0[0]) * ex + (p[1] - s0[1]) * ey) / l2;
            let t = t0.max(0.0).min(1.0);
            let (fx, fy) = (s0[0] + t * ex - p[0], s0[1] + t * ey - p[1]);
            let d = (fx * fx + fy * fy).sqrt();
            if d < best {
                best = d;
                let under = -(q.dz[j] + t * (q.dz[j + 1] - q.dz[j]));
                let out = (j == 0 && t0 < 0.0) || (j == last && t0 > 1.0);
                k = if out { 0.0 } else {
                    (q.hold[j] + t * (q.hold[j + 1] - q.hold[j])).max(0.0).min(1.0)
                        * smooth(1.0 - (under - HOLD_LOW_M[0]) / (HOLD_LOW_M[1] - HOLD_LOW_M[0]))
                };
            }
        }
        if best < reach {
            keep = keep.max(k * smooth(1.0 - (best - q.half) / HOLD_SIDE_M));
        }
    }
    keep
}

/// The change per point (xy, its first-stage graded height z) from the pins. prm: taper (m), gate0, gate1 (m).
pub fn field_core(pts: &[[f64; 2]], z: &[f64], pins: &[Pin], prm: &[f64]) -> Vec<f64> {
    let (taper, gate0, gate1) = (prm[0], prm[1], prm[2]);
    let mut out = vec![0.0f64; pts.len()];
    for (v, p) in pts.iter().enumerate() {
        let (mut sw2, mut swdz, mut wmax) = (0.0f64, 0.0f64, 0.0f64);
        let mut edge = f64::INFINITY;       // (m past the nearest dug road's edge)
        for q in pins {
            let reach = q.half + taper;
            if p[0] < q.lo[0] - reach || p[0] > q.hi[0] + reach || p[1] < q.lo[1] - reach || p[1] > q.hi[1] + reach {
                continue;
            }
            let m = q.xy.len();
            let (mut best, mut bdz, mut bh, mut bw, mut bs, mut bf) = (f64::INFINITY, 0.0f64, 0.0f64, 0.0f64, 0.0f64, 0.0f64);
            for j in 0..m.saturating_sub(1) {
                let (s0, s1) = (q.xy[j], q.xy[j + 1]);
                let (ex, ey) = (s1[0] - s0[0], s1[1] - s0[1]);
                let l2 = ex * ex + ey * ey;
                let t = if l2 > 1e-12 { (((p[0] - s0[0]) * ex + (p[1] - s0[1]) * ey) / l2).max(0.0).min(1.0) } else { 0.0 };
                let (fx, fy) = (s0[0] + t * ex - p[0], s0[1] + t * ey - p[1]);
                let d = (fx * fx + fy * fy).sqrt();
                if d < best {
                    best = d;
                    bdz = q.dz[j] + t * (q.dz[j + 1] - q.dz[j]);
                    bh = q.h[j] + t * (q.h[j + 1] - q.h[j]);
                    bw = q.w[j] + t * (q.w[j + 1] - q.w[j]);
                    bs = q.sh[j] + t * (q.sh[j + 1] - q.sh[j]);
                    if !q.flat.is_empty() { bf = q.flat[j] + t * (q.flat[j + 1] - q.flat[j]); }
                }
            }
            if !(best < reach) {
                continue;
            }
            let wl = if best <= q.half { 1.0 } else { smooth(1.0 - (best - q.half) / taper) };
            // The robust solve publishes a target surface. The first-stage
            // terrain can have a step between two sampled pin heights. Keep
            // plausible crossfall away from the centre, and place the centre
            // at its target even between stations. Compare like lift datums.
            let residual = z[v] + prm.get(3).copied().unwrap_or(0.) - bh;
            // (only over the road itself: past its edge a neighbour's lanes have a crossfall of their own)
            let bf = bf.max(0.0).min(1.0) * smooth(1.0 - (best - q.half) / FLAT_EDGE_M);
            if prm.len() == 4 {
                // (raised to the road on ground that is a slope of its own (GitHub #514): what that slope has across
                // the road is no crossfall. It left the raised ground 2 to 15 cm under the deck it leads onto)
                let crossfall = 0.08 * best * (1.0 - bf);
                bdz += residual.clamp(-crossfall, crossfall) - residual;
            } else if bf > 0.0 {
                bdz -= bf * residual;
            }
            let dh = residual.abs();
            let wg = if dh <= gate0 { 1.0 } else { smooth(1.0 - (dh - gate0) / (gate1 - gate0)) };
            let w = wl * wg * bw.max(0.0).min(1.0);
            if w > 0.0 {
                if bdz < 0.0 { edge = edge.min(best - q.half); }
                // (w^8: the nearer road all but alone, a ramp 10 m off with its own change no longer pulls this
                // one's (Ottawa t4: 0.4 m); twins side by side, equal, still their mean. The share by the distance
                // from the line itself, not flat over the half width (P3c, earthfast 523): on its own line a member
                // all but alone though another's wide deck covers it (Nordschleife A: a 14 m and an 8 m deck 7 m
                // apart, each line given the mean of both changes, 0.2 m off))
                // (and by its share along it: one ground road between two chains' abutments, an approach of each,
                // is each one's near its own abutment: Ottawa t4, the mean of both pulled 0.3 m off at 25 m)
                let wa = smooth(1.0 - best / reach) * wg * bw.max(0.0).min(1.0) * bs.max(0.0).min(1.0);
                let w2 = wa * wa;
                let w8 = (w2 * w2) * (w2 * w2);
                // (a^32: a wide deck's approach 5 m off, a = 0.87, gave way too little at the I-95: 1.5 m)
                let w8 = (w8 * w8) * (w8 * w8);
                sw2 += w8;
                swdz += w8 * bdz;
                if w > wmax {
                    wmax = w;
                }
            }
        }
        if sw2 > 0.0 {
            out[v] = swdz / sw2 * wmax;
            // (a dug road's side slope, 12 m of it, ran on into the road over it past the ends of that road's bridge: a
            // gap up to 5 m deep between the bridge and its approach, GitHub #1700. That road's ground stands up to the
            // dug road's edge, as an abutment does)
            if out[v] < 0.0 && edge > 0.0 {
                out[v] *= 1.0 - held(p, pins) * smooth(edge / HOLD_EDGE_M);
            }
        }
    }
    out
}

fn check_off(off: &[i64], n: usize) -> bool {
    !off.is_empty() && off[0] == 0 && off[off.len() - 1] as usize == n && off.windows(2).all(|w| w[0] <= w[1])
}

/// profile_pin_field(points (n, 2), their graded heights (n,), pin knots (m, 2), pin offsets, pin dz (m,), pin heights
/// today (m,), pin fades (m,), pin shares (m,), pin half widths, params, flat (m,) or None, hold (m,)
/// or None) -> the change per point (n,):
/// see the module's notes.
#[pyfunction]
#[pyo3(signature = (pxy, pz, qxy, qoff, qdz, qh, qw, qs, qhalf, params, qflat = None, qhold = None))]
pub fn profile_pin_field<'py>(py: Python<'py>, pxy: PyReadonlyArray2<'py, f64>, pz: PyReadonlyArray1<'py, f64>,
                              qxy: PyReadonlyArray2<'py, f64>, qoff: Vec<i64>, qdz: PyReadonlyArray1<'py, f64>,
                              qh: PyReadonlyArray1<'py, f64>, qw: PyReadonlyArray1<'py, f64>, qs: PyReadonlyArray1<'py, f64>,
                              qhalf: Vec<f64>,
                              params: Vec<f64>, qflat: Option<PyReadonlyArray1<'py, f64>>,
                              qhold: Option<PyReadonlyArray1<'py, f64>>)
                              -> PyResult<Vec<f64>> {
    let (pxy, pz, qxy, qdz, qh, qw, qs) = (pxy.as_array(), pz.as_array(), qxy.as_array(), qdz.as_array(),
                                           qh.as_array(), qw.as_array(), qs.as_array());
    if pxy.ncols() != 2 || qxy.ncols() != 2 || pz.len() != pxy.nrows() || !check_off(&qoff, qxy.nrows())
        || qhalf.len() + 1 != qoff.len() || qdz.len() != qxy.nrows() || qh.len() != qxy.nrows() || qw.len() != qxy.nrows()
        || qs.len() != qxy.nrows() || qflat.iter().chain(&qhold).any(|f| f.as_array().len() != qxy.nrows())
        || !(PIN_PARAMS..=PIN_PARAMS + 2).contains(&params.len()) || !(params[0] > 0.0) || !(params[2] > params[1]) {
        return Err(PyValueError::new_err("profile_pin_field: bad shapes"));
    }
    let pts: Vec<[f64; 2]> = (0..pxy.nrows()).map(|k| [pxy[[k, 0]], pxy[[k, 1]]]).collect();
    let z: Vec<f64> = pz.iter().copied().collect();
    let pins: Vec<Pin> = (0..qhalf.len()).map(|i| {
        let r = qoff[i] as usize..qoff[i + 1] as usize;
        // (params: a fourth, the points' datum against the pins', asks for the robust solve's crossfall; a fifth: only that)
        let flat = qflat.as_ref().map(|f| r.clone().map(|k| f.as_array()[k]).collect()).unwrap_or_default();
        // (a line that holds nothing anywhere is no hold line)
        let hold: Vec<f64> = qhold.as_ref().map(|f| r.clone().map(|k| f.as_array()[k]).collect()).unwrap_or_default();
        let hold = if hold.iter().any(|&h| h > 0.0) { hold } else { Vec::new() };
        Pin { flat, hold, ..pin(r.clone().map(|k| [qxy[[k, 0]], qxy[[k, 1]]]).collect(), r.clone().map(|k| qdz[k]).collect(),
            r.clone().map(|k| qh[k]).collect(), r.clone().map(|k| qw[k]).collect(), r.map(|k| qs[k]).collect(), qhalf[i]) }
    }).collect();
    Ok(py.detach(|| field_core(&pts, &z, &pins, &params)))
}

#[cfg(test)]
mod tests {
    use super::*;

    const PRM: [f64; 3] = [12.0, 1.0, 3.0];

    #[test]
    fn on_line_exact_tapered_beside_gated_above() {
        let q = pin(vec![[0.0, 0.0], [100.0, 0.0]], vec![2.0, 2.0], vec![10.0, 10.0], vec![1.0, 0.0], vec![1.0, 1.0], 5.0);
        let pts = [[50.0, 0.0], [50.0, 11.0], [50.0, 30.0], [50.0, 2.0], [-6.0, 0.0]];
        let z = [10.0, 10.0, 10.0, 17.0, 10.0];
        let got = field_core(&pts, &z, &[q], &PRM);
        assert!((got[0] - 1.0).abs() < 1e-12);         // (on the line: its dz)
        assert!(got[1] > 0.0 && got[1] < 1.0);         // (in the taper)
        assert_eq!(got[2], 0.0);                       // (past it)
        assert_eq!(got[3], 0.0);                       // (a road 7 m over the approach: its own)
        assert!(got[4] > 0.0 && got[4] < 2.0);         // (behind the first knot, under the deck end: tapered)
    }

    #[test]
    fn a_raised_approach_is_level_across() {
        // (the ground under it falls 7 % across: the road's height kept as crossfall, or, raised, level)
        let mut q = pin(vec![[0.0, 0.0], [100.0, 0.0]], vec![5.0, 5.0], vec![10.0, 10.0], vec![1.0, 1.0], vec![1.0, 1.0], 8.0);
        let (pts, z) = ([[50.0, 6.0], [50.0, -6.0]], [9.58, 10.42]);
        let got = field_core(&pts, &z, &[pin(q.xy.clone(), q.dz.clone(), q.h.clone(), q.w.clone(), q.sh.clone(), 8.0)], &[12.0, 1.0, 3.0, 0.0]);
        assert!((z[0] + got[0] - 14.58).abs() < 1e-9 && (z[1] + got[1] - 15.42).abs() < 1e-9);
        q.flat = vec![1.0, 1.0];
        let got = field_core(&pts, &z, &[q], &[12.0, 1.0, 3.0, 0.0]);
        assert!((z[0] + got[0] - 15.0).abs() < 1e-9 && (z[1] + got[1] - 15.0).abs() < 1e-9);
        // (a road beside it, 2 m and more past its edge, is moved as without it)
        let mut b = pin(vec![[0.0, 0.0], [100.0, 0.0]], vec![5.0, 5.0], vec![10.0, 10.0], vec![1.0, 1.0], vec![1.0, 1.0], 8.0);
        let far = |b: &[Pin]| field_core(&[[50.0, 10.5]], &[9.3], b, &[12.0, 1.0, 3.0, 0.0, 0.0])[0];
        let plain = far(std::slice::from_ref(&b));
        b.flat = vec![1.0, 1.0];
        assert_eq!(far(&[b]), plain);
    }

    #[test]
    fn a_dig_stops_at_the_road_onto_the_deck_over_it() {
        // (a road along y dug 5 m, half 5 m; another at x = 0 crosses it on a deck from y = -5 to 5, its ground runs end there)
        let two = |a: [f64; 2], b: [f64; 2], dz: f64, w: f64, half: f64| pin(vec![a, b], vec![dz; 2], vec![10.0; 2], vec![w; 2], vec![1.0; 2], half);
        let low = || two([0.0, -50.0], [0.0, 50.0], -5.0, 1.0, 5.0);
        let over = |dz: f64| Pin { hold: vec![1.0, 1.0], ..two([5.0, 0.0], [60.0, 0.0], dz, 0.0, 6.0) };
        let at = |x: f64, y: f64, pins: &[Pin]| field_core(&[[x, y]], &[10.0], pins, &PRM)[0];
        assert!(at(8.0, 0.0, &[low()]) < -3.0);                                 // (the dug road's slope alone)
        assert_eq!(at(8.0, 0.0, &[low(), over(0.0)]), 0.0);                     // (whole again on the road above)
        assert_eq!(at(7.0, 5.0, &[low(), over(0.0)]), 0.0);                     // (over its whole width)
        assert_eq!(at(4.0, 0.0, &[low(), over(0.0)]), -5.0);                    // (under the deck: dug)
        assert_eq!(at(8.0, 12.0, &[low(), over(0.0)]), at(8.0, 12.0, &[low()]));   // (beside that road: the slope)
        assert_eq!(at(8.0, 0.0, &[low(), over(-5.0)]), at(8.0, 0.0, &[low()]));    // (one that goes down with it)
        assert_eq!(at(20.0, 0.0, &[over(0.0)]), 0.0);                           // (alone it changes nothing)
        // (a raise is no dig: left)
        let up = two([0.0, -50.0], [0.0, 50.0], 2.0, 1.0, 5.0);
        assert!(at(8.0, 0.0, &[up, over(0.0)]) > 1.0);
    }

    #[test]
    fn twins_mean() {
        let a = pin(vec![[0.0, 0.0], [100.0, 0.0]], vec![1.0, 1.0], vec![0.0, 0.0], vec![1.0, 1.0], vec![1.0, 1.0], 5.0);
        let b = pin(vec![[0.0, 4.0], [100.0, 4.0]], vec![3.0, 3.0], vec![0.0, 0.0], vec![1.0, 1.0], vec![1.0, 1.0], 5.0);
        let got = field_core(&[[50.0, 2.0]], &[0.0], &[a, b], &PRM);
        assert!((got[0] - 2.0).abs() < 1e-12);
    }

    #[test]
    fn faded_member_gives_way() {
        // (another chain's approach ending at this abutment, faded out there: this one's change in full)
        let a = pin(vec![[0.0, 0.0], [100.0, 0.0]], vec![1.0, 1.0], vec![0.0, 0.0], vec![1.0, 1.0], vec![1.0, 1.0], 5.0);
        let b = pin(vec![[-100.0, 0.0], [0.0, 0.0]], vec![0.4, 0.4], vec![0.0, 0.0], vec![1.0, 0.0], vec![1.0, 1.0], 5.0);
        let got = field_core(&[[0.0, 0.0]], &[0.0], &[a, b], &PRM);
        assert!((got[0] - 1.0).abs() < 1e-12);
    }
}
