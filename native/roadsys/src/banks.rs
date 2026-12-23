//! A bridge whose map line ends part way down the side of the cutting (or the valley) it crosses: the ground just past
//! its end is that slope, not the road's. The road there is level with the slope's top, on the fill of the real
//! abutment. Two bridges with only the slope between them left the road dipping 4 m down it (GitHub #1670). One rule
//! for the solver (prof.rs) and the road plans (server/grading.py fill_abutment).

pub const REACH_M: f64 = 30.0;      // m past the bridge's end the slope's top is looked for
pub const TOE_M: f64 = 10.0;        // m past the end the slope's foot is looked for (the bridge may end on the floor)
pub const GRADE: f64 = 0.25;        // a slope no road climbs, over the whole of it ...
pub const RISE_M: f64 = 2.0;        // ... at least this high ...
pub const RISE_MAX_M: f64 = 10.0;   // ... and at most (a cutting deep enough for a railway and its bridge; more: a valley's side)
pub const TOP_GRADE: f64 = 0.10;    // its top: the ground climbs less than this from there on

/// The index of the slope's top in z, the ground heights h m apart from the bridge's end outward (the first within h of
/// it); None: no such slope. ends: z's last is known to be the road's own ground (the next bridge's abutment), so a
/// slope that climbs all the way to it has its top there; else such a slope's top was not seen. Pure.
pub fn top(z: &[f64], h: f64, ends: bool) -> Option<usize> {
    if !(h > 0.0) || z.iter().any(|v| !v.is_finite()) { return None; }
    let n = z.len().min((REACH_M / h).floor() as usize + 1);
    let toe = (0..n.min((TOE_M / h).floor() as usize + 1)).fold(0, |m, i| if z[i] <= z[m] { i } else { m });
    let k = (toe..n).find(|&k| k + 1 >= n || z[k + 1] - z[k] < TOP_GRADE * h)?;
    if k == toe || (k + 1 == n && !(ends && n == z.len())) { return None; }
    let rise = z[k] - z[toe];
    if rise < RISE_M || rise > RISE_MAX_M || rise < GRADE * h * (k - toe) as f64 { None } else { Some(k) }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_top_of_a_cuttings_side() {
        assert_eq!(top(&[115.5, 117.5, 121.0, 123.2, 123.3, 123.2, 123.1], 5.0, false), Some(3));
    }

    #[test]
    fn a_slope_up_to_the_next_bridge() {
        let z = [115.9, 117.5, 121.3, 123.6];
        assert_eq!(top(&z, 5.0, true), Some(3));
        assert_eq!(top(&z, 5.0, false), None, "still climbing where it was last seen");
    }

    #[test]
    fn a_road_that_climbs_keeps_its_ground() {
        let hill: Vec<f64> = (0..7).map(|i| 100.0 + 0.18 * 5.0 * i as f64).collect();
        assert_eq!(top(&hill, 5.0, true), None);
        assert_eq!(top(&[100.0, 101.4, 101.5, 101.5], 5.0, true), None, "a step under two metres");
        assert_eq!(top(&[100.0, 99.0, 104.0, 104.0], 5.0, true), Some(2), "from the cutting's floor");
        assert_eq!(top(&[100.0, 99.0, 98.0, 97.0, 101.0, 101.0], 5.0, true), None, "a road that goes down");
        assert_eq!(top(&[100.0, 106.0, 112.0, 112.0], 5.0, true), None, "twelve metres: a valley's side");
        assert_eq!(top(&[100.0], 5.0, true), None);
        assert_eq!(top(&[], 5.0, true), None);
        assert_eq!(top(&[100.0, f64::NAN, 104.0, 104.0], 5.0, true), None);
    }
}
