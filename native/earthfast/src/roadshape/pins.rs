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
//! (690, tq252 R2) A member may carry its own taper per knot (qtaper: a dig's at most 8 % across, roadsys.dig_taper),
//! linear between its knots at the foot like dz, for both its distance weight and its share's reach; without it every
//! member takes params' taper (the same bits as before).
//! (tq259) A knot with a non-finite x/y, dz, height today, fade, share or own taper is MISSING: its two segments are
//! not part of its member (a segment's change is its own two knots' alone: no fill from another knot, so the field is a
//! function of the line, never of which of its knots a query clipped in); the member stays one member, its nearest
//! segment among the rest. A point with a non-finite graded height takes no change. Configuration that is not finite
//! (params, a half width) or a finite taper <= 0 raises ValueError.
//! Pure, basic IEEE operations and sqrt only (no FMA, no libm), fixed loop order: the same on every platform.
use numpy::{PyReadonlyArray1, PyReadonlyArray2};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

pub const PIN_PARAMS: usize = 3;

pub struct Pin {
    pub xy: Vec<[f64; 2]>,
    pub dz: Vec<f64>,
    pub h: Vec<f64>,
    pub w: Vec<f64>,
    pub sh: Vec<f64>,       // (its share along it: 1 at its abutment, less away from it, 523)
    pub tp: Vec<f64>,       // (690: its taper per knot; empty: params' taper)
    pub tmax: f64,          // (the largest of tp over its present knots; 0 when empty)
    pub ok: Vec<bool>,      // (tq259: a knot present: every input finite; a segment counts only with both ends present)
    pub half: f64,
    pub lo: [f64; 2],
    pub hi: [f64; 2],
}

pub fn pin(xy: Vec<[f64; 2]>, dz: Vec<f64>, h: Vec<f64>, w: Vec<f64>, sh: Vec<f64>, half: f64) -> Pin {
    pin_t(xy, dz, h, w, sh, Vec::new(), half)
}

/// (tq259, Codex r252r3) The one rule for a knot's inputs: a knot whose x/y, dz, height today, fade, share or own taper
/// (when the member has one) is not finite is MISSING; its two segments are skipped by field_core. Round 3 (tq255) gave
/// it its nearest finite knot's height instead: that knot could lie outside the part of the line a query clipped in, so
/// the same point's change depended on the box (Codex: 1.25 m vs 0 m), and its own taper still steered its segments.
/// With every input finite: every knot present, the same bits as before.
pub fn present(xy: &[[f64; 2]], dz: &[f64], h: &[f64], w: &[f64], sh: &[f64], tp: &[f64]) -> Vec<bool> {
    (0..xy.len()).map(|k| {
        xy[k][0].is_finite() && xy[k][1].is_finite() && dz[k].is_finite() && h[k].is_finite() && w[k].is_finite()
            && sh[k].is_finite() && (tp.is_empty() || tp[k].is_finite())
    }).collect()
}

/// (690) A member with its own taper per knot (tp: as many as its knots, each > 0).
pub fn pin_t(xy: Vec<[f64; 2]>, dz: Vec<f64>, h: Vec<f64>, w: Vec<f64>, sh: Vec<f64>, tp: Vec<f64>,
             half: f64) -> Pin {
    let ok = present(&xy, &dz, &h, &w, &sh, &tp);
    let mut tmax = 0.0f64;
    for (k, &t) in tp.iter().enumerate() {
        if ok[k] && t > tmax {
            tmax = t;
        }
    }
    // (the box of its present knots: every segment that counts lies in it)
    let mut lo = [f64::INFINITY; 2];
    let mut hi = [f64::NEG_INFINITY; 2];
    for (k, p) in xy.iter().enumerate() {
        if !ok[k] {
            continue;
        }
        for d in 0..2 {
            if p[d] < lo[d] {
                lo[d] = p[d];
            }
            if p[d] > hi[d] {
                hi[d] = p[d];
            }
        }
    }
    Pin { xy, dz, h, w, sh, tp, tmax, ok, half, lo, hi }
}

fn smooth(f: f64) -> f64 {
    let f = f.max(0.0).min(1.0);
    f * f * (3.0 - 2.0 * f)
}

/// The change per point (xy, its first-stage graded height z) from the pins. prm: taper (m), gate0, gate1 (m).
pub fn field_core(pts: &[[f64; 2]], z: &[f64], pins: &[Pin], prm: &[f64]) -> Vec<f64> {
    let (taper, gate0, gate1) = (prm[0], prm[1], prm[2]);
    let mut out = vec![0.0f64; pts.len()];
    for (v, p) in pts.iter().enumerate() {
        let (mut sw2, mut swdz, mut wmax) = (0.0f64, 0.0f64, 0.0f64);
        for q in pins {
            let own = !q.tp.is_empty();
            let reach = q.half + if own { q.tmax } else { taper };
            if p[0] < q.lo[0] - reach || p[0] > q.hi[0] + reach || p[1] < q.lo[1] - reach || p[1] > q.hi[1] + reach {
                continue;
            }
            let m = q.xy.len();
            let (mut best, mut bdz, mut bh, mut bw, mut bs, mut bt) = (f64::INFINITY, 0.0f64, 0.0f64, 0.0f64, 0.0f64, taper);
            for j in 0..m.saturating_sub(1) {
                if !(q.ok[j] && q.ok[j + 1]) {
                    continue;           // (tq259: a segment with a missing end is not part of the member)
                }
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
                    if own {
                        bt = q.tp[j] + t * (q.tp[j + 1] - q.tp[j]);
                    }
                }
            }
            // (690: the member's own taper at the foot; without one, params' (reach as above))
            let (taper, reach) = if own { (bt, q.half + bt) } else { (taper, reach) };
            if !(best < reach) {
                continue;
            }
            let wl = if best <= q.half { 1.0 } else { smooth(1.0 - (best - q.half) / taper) };
            // The robust solve publishes a target surface. The first-stage
            // terrain can have a step between two sampled pin heights. Keep
            // plausible crossfall away from the centre, and place the centre
            // at its target even between stations. Compare like lift datums.
            let residual = z[v] + prm.get(3).copied().unwrap_or(0.) - bh;
            if prm.len() == 4 {
                let crossfall = 0.08 * best;
                bdz += residual.clamp(-crossfall, crossfall) - residual;
            }
            let dh = residual.abs();
            let wg = if dh <= gate0 { 1.0 } else { smooth(1.0 - (dh - gate0) / (gate1 - gate0)) };
            let w = wl * wg * bw.max(0.0).min(1.0);
            if w > 0.0 {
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
        }
    }
    out
}

fn check_off(off: &[i64], n: usize) -> bool {
    !off.is_empty() && off[0] == 0 && off[off.len() - 1] as usize == n && off.windows(2).all(|w| w[0] <= w[1])
}

/// profile_pin_field(points (n, 2), their graded heights (n,), pin knots (m, 2), pin offsets, pin dz (m,), pin heights
/// today (m,), pin fades (m,), pin shares (m,), pin half widths, params, qtaper (m,) or None: each knot's own taper,
/// 690) -> the change per point (n,): see the module's notes.
#[pyfunction]
#[pyo3(signature = (pxy, pz, qxy, qoff, qdz, qh, qw, qs, qhalf, params, qtaper=None))]
pub fn profile_pin_field<'py>(py: Python<'py>, pxy: PyReadonlyArray2<'py, f64>, pz: PyReadonlyArray1<'py, f64>,
                              qxy: PyReadonlyArray2<'py, f64>, qoff: Vec<i64>, qdz: PyReadonlyArray1<'py, f64>,
                              qh: PyReadonlyArray1<'py, f64>, qw: PyReadonlyArray1<'py, f64>, qs: PyReadonlyArray1<'py, f64>,
                              qhalf: Vec<f64>,
                              params: Vec<f64>, qtaper: Option<PyReadonlyArray1<'py, f64>>)
                              -> PyResult<Vec<f64>> {
    let (pxy, pz, qxy, qdz, qh, qw, qs) = (pxy.as_array(), pz.as_array(), qxy.as_array(), qdz.as_array(),
                                           qh.as_array(), qw.as_array(), qs.as_array());
    if pxy.ncols() != 2 || qxy.ncols() != 2 || pz.len() != pxy.nrows() || !check_off(&qoff, qxy.nrows())
        || qhalf.len() + 1 != qoff.len() || qdz.len() != qxy.nrows() || qh.len() != qxy.nrows() || qw.len() != qxy.nrows()
        || qs.len() != qxy.nrows()
        || !(PIN_PARAMS..=PIN_PARAMS + 1).contains(&params.len()) {
        return Err(PyValueError::new_err("profile_pin_field: bad shapes"));
    }
    // (tq259, Codex r252r3 P3: configuration is never data: a non-finite taper, gate or lift, or half width, raised
    // nothing and silently widened or closed every member's reach (+inf taper extended a cut; +inf gate admitted a point
    // 13 m above its pin))
    if !params.iter().all(|v| v.is_finite()) || !(params[0] > 0.0) || !(params[2] > params[1])
        || !qhalf.iter().all(|&v| v.is_finite() && v >= 0.0) {
        return Err(PyValueError::new_err("profile_pin_field: bad params"));
    }
    let qt: Vec<f64> = match &qtaper {
        Some(a) => a.as_array().iter().copied().collect(),
        None => Vec::new(),
    };
    // (a non-finite taper is a missing knot's (present); a finite one <= 0 is a caller's error)
    if qtaper.is_some() && (qt.len() != qxy.nrows() || qt.iter().any(|&t| t.is_finite() && !(t > 0.0))) {
        return Err(PyValueError::new_err("profile_pin_field: bad qtaper"));
    }
    let pts: Vec<[f64; 2]> = (0..pxy.nrows()).map(|k| [pxy[[k, 0]], pxy[[k, 1]]]).collect();
    let z: Vec<f64> = pz.iter().copied().collect();
    let pins: Vec<Pin> = (0..qhalf.len()).map(|i| {
        let r = qoff[i] as usize..qoff[i + 1] as usize;
        let tp = if qt.is_empty() { Vec::new() } else { qt[r.clone()].to_vec() };
        pin_t(r.clone().map(|k| [qxy[[k, 0]], qxy[[k, 1]]]).collect(), r.clone().map(|k| qdz[k]).collect(),
              r.clone().map(|k| qh[k]).collect(), r.clone().map(|k| qw[k]).collect(), r.map(|k| qs[k]).collect(), tp, qhalf[i])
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

    /// (690, tq252 R2) A member's own taper widens its fade: 2 m of dig over a 25 m taper (8 %) still pulls a point
    /// 20 m past its edge, which a 12 m taper left alone; a taper equal to params' gives params' bits exactly.
    #[test]
    fn own_taper_widens_the_fade() {
        let mk = |tp: Vec<f64>| pin_t(vec![[0.0, 0.0], [100.0, 0.0]], vec![-2.0, -2.0], vec![10.0, 10.0], vec![1.0, 1.0], vec![1.0, 1.0], tp, 5.0);
        let pts = [[50.0, 0.0], [50.0, 11.0], [50.0, 25.0]];
        let z = [10.0, 10.0, 10.0];
        let base = field_core(&pts, &z, &[mk(Vec::new())], &PRM);
        let same = field_core(&pts, &z, &[mk(vec![12.0, 12.0])], &PRM);
        assert_eq!(base, same);
        let wide = field_core(&pts, &z, &[mk(vec![25.0, 25.0])], &PRM);
        assert_eq!(base[2], 0.0);
        assert!(wide[2] < 0.0 && wide[2] > -2.0, "{:?}", wide);
        assert!(wide[1] < base[1], "{:?} {:?}", wide, base);
        assert_eq!(wide[0], -2.0);
        // (the wall's steepest step over 1 m: at most 1.5 x 2 m / 25 m, the smoothstep's peak)
        let xs: Vec<[f64; 2]> = (0..40).map(|k| [50.0, 5.0 + k as f64]).collect();
        let f = field_core(&xs, &vec![10.0; 40], &[mk(vec![25.0, 25.0])], &PRM);
        for k in 1..40 {
            assert!((f[k] - f[k - 1]).abs() <= 1.5 * 2.0 / 25.0 + 1e-9, "{k}: {:?}", f);
        }
    }

    /// (tq259) A missing knot removes its two segments and nothing else: whatever its values (NaN, inf, any finite
    /// number) the field is the same; a point whose nearest segments were the missing knot's takes the next segment's
    /// (its foot at the knot before, its full change), never a fill; the member's other segments keep their bits.
    #[test]
    fn missing_knot_removes_its_segments() {
        let xy = vec![[0.0, 0.0], [2.5, 0.0], [5.0, 0.0], [7.5, 0.0], [10.0, 0.0]];
        let mk = |k: usize, v: f64, which: usize| {
            let (mut dz, mut h, mut w, mut sh) = (vec![-2.0; 5], vec![10.0; 5], vec![1.0; 5], vec![1.0; 5]);
            let mut p = xy.clone();
            match which {
                0 => dz[k] = v,
                1 => h[k] = v,
                2 => w[k] = v,
                3 => sh[k] = v,
                _ => p[k][0] = v,
            }
            pin(p, dz, h, w, sh, 4.0)
        };
        let pts = [[5.0, 1.0], [3.0, 1.0], [0.5, 1.0], [9.5, 1.0], [5.0, 30.0]];
        let z = [10.0; 5];
        let ref_ = field_core(&pts, &z, &[mk(2, f64::NAN, 1)], &PRM);
        // (beside the missing knot: the knot before's full change, 2.5 m along the line, within the half width)
        assert_eq!(ref_[0], -2.0);
        for which in 0..5 {
            for v in [f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
                assert_eq!(field_core(&pts, &z, &[mk(2, v, which)], &PRM), ref_, "{which} {v}");
            }
        }
        // (every knot missing: no member)
        let none = pin(xy.clone(), vec![f64::NAN; 5], vec![10.0; 5], vec![1.0; 5], vec![1.0; 5], 4.0);
        assert_eq!(field_core(&pts, &z, &[none], &PRM), vec![0.0; 5]);
        // (a missing knot's own taper is never read; a non-finite own taper is a missing knot)
        let tp = |t: f64| pin_t(xy.clone(), vec![-2.0; 5], vec![10.0, 10.0, f64::NAN, 10.0, 10.0], vec![1.0; 5],
                                vec![1.0; 5], vec![12.0, 12.0, t, 12.0, 12.0], 4.0);
        let a = field_core(&pts, &z, &[tp(12.0)], &PRM);
        assert_eq!(a, field_core(&pts, &z, &[tp(62.5)], &PRM));
        let b = pin_t(xy.clone(), vec![-2.0; 5], vec![10.0; 5], vec![1.0; 5], vec![1.0; 5],
                      vec![12.0, 12.0, f64::INFINITY, 12.0, 12.0], 4.0);
        assert_eq!(a, field_core(&pts, &z, &[b], &PRM));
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
