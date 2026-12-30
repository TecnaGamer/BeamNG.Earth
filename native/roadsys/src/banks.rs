//! A bridge whose map line ends part way down the side of the cutting (or the valley) it crosses: the ground just past
//! its end is that slope, not the road's. The road there is level with the slope's top, on the fill of the real
//! abutment. Two bridges with only the slope between them left the road dipping 4 m down it (GitHub #1670). One rule
//! for the solver (prof.rs) and the road plans (server/grading.py fill_abutment).

pub const REACH_M: f64 = 30.0;      // m past the bridge's end the slope's top is looked for
pub const TRAM_REACH_M: f64 = 45.0; // ... of a tram line's (gentler, so longer)
pub const TOE_M: f64 = 10.0;        // m past the end the slope's foot is looked for (the bridge may end on the floor)
pub const GRADE: f64 = 0.25;        // a slope no road climbs, over the whole of it ...
pub const TRAM_GRADE: f64 = 0.15;   // ... and no busway or tram line (Prague, the bridge west of Albertov: 22 %) ...
pub const NEAR_M: f64 = 0.5;         // m from its lowest and its highest point a tram line's slope begins and ends
pub const LEVEL_M: f64 = 10.0;      // m past the top of a tram line's slope that have to be seen, level
pub const TOE_FLAT_M: f64 = 5.0;    // m of level ground at the end, for a tram line's slope whose top was not seen
pub const RISE_M: f64 = 2.0;        // ... at least this high ...
pub const RISE_MAX_M: f64 = 10.0;   // ... and at most (a cutting deep enough for a railway and its bridge; more: a valley's side)
pub const TOP_GRADE: f64 = 0.10;    // its top: the ground climbs less than this from there on

/// The slope a road of class cls does not climb. Pure.
pub fn grade_of(cls: &str) -> f64 { if cls == "busway" { TRAM_GRADE } else { GRADE } }

/// How far past the bridge's end the top of such a slope is looked for (m). Pure.
pub fn reach_of(grade: f64) -> f64 { if grade < GRADE { TRAM_REACH_M } else { REACH_M } }

/// How far past the bridge's end the ground has to be read to tell (m): top takes a shorter z for one whose line ends there.
pub fn look_of(grade: f64) -> f64 { reach_of(grade) + if grade < GRADE { LEVEL_M } else { 0.0 } }

/// The index of the slope's top in z, the ground heights h m apart from the bridge's end outward (the first within h of
/// it); None: no such slope. ends: z's last is known to be the road's own ground (the next bridge's abutment), so a
/// slope that climbs all the way to it has its top there; else such a slope's top was not seen. grade: the
/// slope this kind of road does not climb (grade_of). Pure.
pub fn top(z: &[f64], h: f64, ends: bool, grade: f64) -> Option<usize> {
    if !(h > 0.0) || z.iter().any(|v| !v.is_finite()) { return None; }
    let n = z.len().min((reach_of(grade) / h).floor() as usize + 1);
    let mut toe = (0..n.min((TOE_M / h).floor() as usize + 1)).fold(0, |m, i| if z[i] <= z[m] { i } else { m });
    let k = if grade < GRADE {
        // (a tram line's slope, longer and gentler, need not climb evenly: from the last point still near its lowest to
        // the first one near its highest, also where the line forks before its top. A hill it climbs on from the bridge
        // is no such slope: either its top is seen, level behind it, or it begins at the cutting's level floor)
        toe = (toe..n.min((TOE_M / h).floor() as usize + 1)).filter(|&i| z[i] <= z[toe] + NEAR_M).last()?;
        let high = z[toe..n].iter().fold(z[toe], |m, &v| if v > m { v } else { m });
        let k = (toe..n).find(|&k| z[k] >= high - NEAR_M)?;
        let (level, all) = ((LEVEL_M / h).ceil() as usize, (look_of(grade) / h).floor() as usize + 1);
        let seen = k + level < z.len() && z[k + level] - z[k] < TOP_GRADE * h * level as f64;
        let line_ends = z.len() < all;
        if !seen && !(line_ends && ((ends && n == z.len()) || toe as f64 * h >= TOE_FLAT_M)) { return None; }
        k
    } else {
        let k = (toe..n).find(|&k| k + 1 >= n || z[k + 1] - z[k] < TOP_GRADE * h)?;
        if k + 1 == n && !(ends && n == z.len()) { return None; }
        k
    };
    if k == toe { return None; }
    let rise = z[k] - z[toe];
    if rise < RISE_M || rise > RISE_MAX_M || rise < grade * h * (k - toe) as f64 { None } else { Some(k) }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_top_of_a_cuttings_side() {
        assert_eq!(top(&[115.5, 117.5, 121.0, 123.2, 123.3, 123.2, 123.1], 5.0, false, GRADE), Some(3));
    }

    #[test]
    fn a_slope_up_to_the_next_bridge() {
        let z = [115.9, 117.5, 121.3, 123.6];
        assert_eq!(top(&z, 5.0, true, GRADE), Some(3));
        assert_eq!(top(&z, 5.0, false, GRADE), None, "still climbing where it was last seen");
    }

    #[test]
    fn a_tram_line_climbs_less() {
        let z = [196.1, 196.6, 198.1, 199.9, 200.7, 200.7, 200.7];      // (22 %)
        assert_eq!(top(&z, 5.0, false, grade_of("busway")), Some(4));
        assert_eq!(top(&z, 5.0, false, grade_of("tertiary")), None);
        // (as measured there: the slope begins gently, has a gentle metre half way up, and its top is 27 m from the end)
        let uneven = [196.5, 196.5, 196.4, 196.5, 196.6, 196.8, 197.0, 197.3, 197.6, 198.0, 198.2, 199.1, 199.4, 199.9, 200.3, 200.6, 200.9, 201.1,
                      201.3, 201.3, 201.4, 201.4, 201.4, 201.3];
        assert_eq!(top(&uneven, 1.71, false, grade_of("busway")), Some(16));
        assert_eq!(top(&uneven[..14], 1.71, false, grade_of("busway")), Some(12), "the line forks before the top");
        assert_eq!(top(&uneven, 1.71, false, grade_of("tertiary")), None);
        let ramp = [196.0, 196.5, 197.0, 197.5, 198.0, 198.0, 198.0];   // (10 %: a tram's ramp)
        assert_eq!(top(&ramp, 5.0, false, grade_of("busway")), None);
        // (a hillside it climbs on from the bridge, seen as far as it is looked at or to the line's end: no slope of a cutting)
        for grade in [0.12, 0.16, 0.2, 0.22] {
            for n in [5, 9, 24] {
                let hill: Vec<f64> = (0..n).map(|i| 100.0 + grade * 5.0 * i as f64).collect();
                assert_eq!(top(&hill, 5.0, false, grade_of("busway")), None, "{grade} {n}");
            }
        }
    }

    /// The solver (a sample every 5 m, some first metres on) and the plans (every 2 m) find the same top, or both none.
    #[test]
    fn a_tram_lines_slope_is_told_alike_by_solver_and_plans() {
        let found = |g: &dyn Fn(f64) -> f64, h: f64, first: f64| {
            let z: Vec<f64> = (0..).map(|i| first + h * i as f64).take_while(|&x| x <= look_of(TRAM_GRADE) + h).map(g).collect();
            top(&z, h, false, TRAM_GRADE).map(|k| z[k])
        };
        for (flat, grade, up, want) in [(8.0, 0.18, 100.0, None), (6.0, 0.20, 100.0, None), (0.0, 0.17, 40.0, Some(6.8)), (0.0, 0.17, 42.0, Some(7.14)),
                                        (0.0, 0.22, 40.0, Some(8.8)), (8.0, 0.22, 27.0, Some(4.18))] {
            let g = |x: f64| grade * (x.min(up) - flat).max(0.0);
            assert_eq!(found(&g, 2.0, 0.0).is_some(), want.is_some(), "plans {flat} {grade} {up}");
            for i in 0..20 {
                let got = found(&g, 5.0, 0.25 * i as f64);
                assert_eq!(got.is_some(), want.is_some(), "solver {flat} {grade} {up} from {i}");
                if let (Some(a), Some(b)) = (got, want) { assert!((a - b).abs() <= NEAR_M + 1e-9, "{a} {b}"); }
            }
        }
    }

    #[test]
    fn a_road_that_climbs_keeps_its_ground() {
        let hill: Vec<f64> = (0..7).map(|i| 100.0 + 0.18 * 5.0 * i as f64).collect();
        assert_eq!(top(&hill, 5.0, true, GRADE), None);
        assert_eq!(top(&[100.0, 101.4, 101.5, 101.5], 5.0, true, GRADE), None, "a step under two metres");
        assert_eq!(top(&[100.0, 99.0, 104.0, 104.0], 5.0, true, GRADE), Some(2), "from the cutting's floor");
        assert_eq!(top(&[100.0, 99.0, 98.0, 97.0, 101.0, 101.0], 5.0, true, GRADE), None, "a road that goes down");
        assert_eq!(top(&[100.0, 106.0, 112.0, 112.0], 5.0, true, GRADE), None, "twelve metres: a valley's side");
        assert_eq!(top(&[100.0], 5.0, true, GRADE), None);
        assert_eq!(top(&[], 5.0, true, GRADE), None);
        assert_eq!(top(&[100.0, f64::NAN, 104.0, 104.0], 5.0, true, GRADE), None);
    }
}
