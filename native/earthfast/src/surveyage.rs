//! Is a survey older than the bridge it is asked for? It then has the ground there from before the bridge: a "measured
//! deck" that lies on the road it crosses. One spot well over the ground does not make it a bridge: in Woodbury, Minnesota
//! (GitHub #2156) a ditch beside the interstate, 2.4 m under the survey's line, had the whole old survey trusted, and the
//! new bridge lay on the lanes for 80 m. The road system has the same rule for its own structures (roadsys prof.rs,
//! QP 12): judged where the bridge has to stand high, unless the survey saw it stand along a good part of it.

use numpy::PyReadonlyArray1;
use pyo3::prelude::*;

/// m: a measured height at most this far over the ground is that ground's (roads.OBS_NO_DECK_M) ...
const NO_DECK_M: f64 = 2.0;
/// ... where the solve stands this much higher (roads.OBS_STALE_M).
const STALE_M: f64 = 3.5;
/// m a measured deck stands over its ground where the survey saw it stand, and the share of its measured stations that
/// has to (prof.rs SEEN_M, SEEN_SHARE).
const SEEN_M: f64 = 3.0;
const SEEN_SHARE: f64 = 0.25;
/// m under the solve's highest stand over the ground that still count as where it stands highest.
const TOP_M: f64 = 1.0;
/// m along a bridge from a road it crosses its measured height is looked for (prof.rs STALE_NEAR_M).
const NEAR_M: f64 = 15.0;

/// Does the survey o have the bridge standing over the ground g along SEEN_SHARE of its measured stations?
fn seen(o: &[f64], g: &[f64]) -> bool {
    let up: Vec<f64> = o.iter().zip(g).map(|(o, g)| o - g).filter(|d| d.is_finite()).collect();
    !up.is_empty() && up.iter().filter(|&&d| d >= SEEN_M).count() as f64 >= SEEN_SHARE * up.len() as f64
}

/// Per station of a deck: o the survey, z the solve, g the ground (NaN: none). Older where the solve stands highest over
/// the ground: the survey's median there is on the ground, STALE_M or more under the solve.
pub(crate) fn older(o: &[f64], z: &[f64], g: &[f64]) -> bool {
    let stand: Vec<f64> = z.iter().zip(g).map(|(z, g)| z - g).collect();
    let top = stand.iter().copied().filter(|d| d.is_finite()).fold(f64::NEG_INFINITY, f64::max);
    if !top.is_finite() || seen(o, g) {
        return false;
    }
    let mut there: Vec<f64> = (0..o.len()).filter(|&i| stand[i] >= top - TOP_M)
        .map(|i| o[i] - g[i]).filter(|d| d.is_finite()).collect();
    if there.is_empty() {
        return false;
    }
    there.sort_by(f64::total_cmp);
    let mid = there[there.len() / 2];
    mid < NO_DECK_M && top - mid > STALE_M
}

/// The same without a solve: older where the survey, at the station nearest every arc in `at` (the roads the bridge
/// crosses; measured within NEAR_M of it), is on the ground. False where none is measured.
pub(crate) fn older_at(o: &[f64], g: &[f64], s: &[f64], at: &[f64]) -> bool {
    let mut any = false;
    for &a in at {
        let near = (0..o.len()).filter(|&i| (o[i] - g[i]).is_finite() && (s[i] - a).abs() <= NEAR_M)
            .min_by(|&i, &j| (s[i] - a).abs().total_cmp(&(s[j] - a).abs()));
        if let Some(i) = near {
            if o[i] - g[i] >= NO_DECK_M {
                return false;
            }
            any = true;
        }
    }
    any && !seen(o, g)
}

fn own(a: &PyReadonlyArray1<'_, f64>) -> Vec<f64> { a.as_array().iter().copied().collect() }

/// roads.BridgeProfiles._observed: older(). Arrays of one length.
#[pyfunction]
pub fn survey_older(o: PyReadonlyArray1<'_, f64>, z: PyReadonlyArray1<'_, f64>, g: PyReadonlyArray1<'_, f64>) -> bool {
    let (o, z, g) = (own(&o), own(&z), own(&g));
    o.len() == z.len() && o.len() == g.len() && older(&o, &z, &g)
}

/// grading._Planner._survey_older: older_at(). o, g, s of one length.
#[pyfunction]
pub fn survey_older_at(o: PyReadonlyArray1<'_, f64>, g: PyReadonlyArray1<'_, f64>, s: PyReadonlyArray1<'_, f64>,
                       at: PyReadonlyArray1<'_, f64>) -> bool {
    let (o, g, s) = (own(&o), own(&g), own(&s));
    o.len() == g.len() && o.len() == s.len() && older_at(&o, &g, &s, &own(&at))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn n(k: usize) -> Vec<f64> { (0..k).map(|i| 4.0 * i as f64).collect() }

    /// (#2156: the interstate at 309 under stations 12 to 20, the old bank beside it 2.4 m over a ditch)
    fn woodbury() -> (Vec<f64>, Vec<f64>, Vec<f64>) {
        let g: Vec<f64> = (0..40).map(|i| if i < 5 { 312.0 } else { 309.0 }).collect();
        let o = (0..40).map(|i| [312.0, 312.0, 312.0, 312.0, 312.0, 311.4, 311.2, 310.6, 310.1][..].get(i).copied()
            .unwrap_or(309.0)).collect();
        let z = (0..40).map(|i| 315.5 - 0.2 * (i as f64 - 16.0).abs()).collect();
        (o, z, g)
    }

    #[test]
    fn a_ditch_does_not_make_an_old_survey_a_bridge() {
        let (o, z, g) = woodbury();
        assert!(o.iter().zip(&g).any(|(o, g)| o - g > NO_DECK_M));
        assert!(older(&o, &z, &g));
        assert!(older_at(&o, &g, &n(40), &[50.0, 72.0]));
    }

    #[test]
    fn a_measured_bridge_is_kept() {
        // (over a road in a cutting: high only there)
        let g: Vec<f64> = (0..20).map(|i| if (8..12).contains(&i) { 303.0 } else { 310.0 }).collect();
        let (o, z) = (vec![310.0; 20], vec![311.0; 20]);
        assert!(!older(&o, &z, &g) && !older_at(&o, &g, &n(20), &[38.0]));
        // (a road passing under its first metres only, on the embankment there: the rest was seen to stand)
        let g: Vec<f64> = (0..20).map(|i| if i < 6 { 309.5 } else { 304.0 }).collect();
        assert!(!older_at(&o, &g, &n(20), &[8.0]));
        // (low, as the solve has it too)
        assert!(!older(&o, &vec![312.0; 20], &vec![309.0; 20]));
    }

    #[test]
    fn nothing_measured_is_not_old() {
        let (_, z, g) = woodbury();
        let o = vec![f64::NAN; 40];
        assert!(!older(&o, &z, &g) && !older_at(&o, &g, &n(40), &[50.0]) && !older_at(&z, &g, &n(40), &[]));
    }
}
