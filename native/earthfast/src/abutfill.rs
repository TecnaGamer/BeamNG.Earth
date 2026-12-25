//! A short road between two bridges (server/grading.py plan_roads, after wyo-backroads' fill_abutment there): its map
//! line ends down the embankment at both ends. fill_abutment reads the road's grade from the stretch behind one end,
//! and on a short road that stretch holds the other bridge's embankment: a level road between two motorway bridges in
//! New Britain, Connecticut read as climbing 8 %, and was laid 5 m over its ground at one bridge, 7 m of fall within a
//! few metres behind it. Here both ends are filled at once, by the grade of the ground between the two embankments.
use numpy::{IntoPyArray, PyArray1, PyReadonlyArray1};
use pyo3::prelude::*;

/// fill_abutment's own limits (grading.ABUT_*).
#[derive(Clone, Copy)]
pub struct Limits {
    /// m from a bridge's end the road is checked ...
    pub near: f64,
    /// ... against its grade from there to this far.
    pub far: f64,
    /// A fall this much steeper than that grade is the embankment's side.
    pub steep: f64,
    /// m: a smaller fill is left out.
    pub min: f64,
    /// m filled at most.
    pub max: f64,
}

/// Fewer samples than this between the two embankments give no grade (fill_abutment's own count).
const MIN_SAMPLES: usize = 4;

/// The straight line (height at sample 0, m a sample) through the samples a..b of z, least squares.
fn line(z: &[f64], a: usize, b: usize) -> (f64, f64) {
    let n = (b - a) as f64;
    let mi = (a + b - 1) as f64 / 2.0;
    let mz = z[a..b].iter().sum::<f64>() / n;
    let (mut num, mut den) = (0.0, 0.0);
    for (i, v) in z.iter().enumerate().take(b).skip(a) {
        let d = i as f64 - mi;
        num += d * (v - mz);
        den += d * d;
    }
    let k = num / den;
    (mz - k * mi, k)
}

/// How many samples at the end of z that `at` counts from belong to its embankment: up to the last step within near
/// samples of it that climbs away from the end more than steep, and the sample after it.
fn bank(z: &[f64], at: impl Fn(usize) -> usize, near: usize, rise: f64) -> usize {
    (0..near)
        .rev()
        .find(|&i| z[at(i + 1)] - z[at(i)] > rise)
        .map_or(0, |i| i + 2)
}

/// The profile z (a sample every step m) of a road with a bridge at both ends, each end filled as fill_abutment fills
/// one, the other bridge's embankment left out of the grade. None where the two are too far apart to meet in one
/// grade (fill_abutment reads each end right) or too close for one.
pub fn between_bridges(z: &[f64], step: f64, lim: Limits) -> Option<Vec<f64>> {
    if !(step > 0.0) || z.iter().any(|v| !v.is_finite()) {
        return None;
    }
    let n = z.len();
    let near = (0..n).take_while(|&i| (i as f64) * step < lim.near).count();
    if n.saturating_sub(1) as f64 * step >= lim.near + lim.far || n < near + MIN_SAMPLES {
        return None;
    }
    let rise = lim.steep * step;
    let banks = [
        bank(z, |i| i, near, rise),
        bank(z, |i| n - 1 - i, near, rise),
    ];
    let mut out = z.to_vec();
    for end in [false, true] {
        let at = |i: usize| if end { n - 1 - i } else { i };
        // (from near this end to far from it, or to the other's embankment)
        let last = (n - banks[usize::from(!end)]).min((lim.far / step) as usize + 1);
        if last < near + MIN_SAMPLES {
            return None;
        }
        let (a, b) = if end {
            (n - last, n - near)
        } else {
            (near, last)
        };
        let (z0, k) = line(z, a, b);
        // (the grade away from this end)
        let grade = if end { -k } else { k };
        let want = |i: usize| z0 + k * at(i) as f64;
        let steepest = (0..near)
            .map(|i| z[at(i + 1)] - z[at(i)] - grade)
            .fold(f64::NEG_INFINITY, f64::max);
        if want(0) - z[at(0)] < lim.min || steepest < rise {
            continue;
        }
        for i in 0..near {
            out[at(i)] = z[at(i)].max(want(i)).min(z[at(i)] + lim.max);
        }
    }
    Some(out)
}

/// between_bridges for grading.plan_roads: limits (near, far, steep, min, max). None: nothing to do here.
#[pyfunction]
pub fn abut_between<'py>(
    py: Python<'py>,
    z: PyReadonlyArray1<'py, f64>,
    step: f64,
    limits: (f64, f64, f64, f64, f64),
) -> PyResult<Option<Bound<'py, PyArray1<f64>>>> {
    let (near, far, steep, min, max) = limits;
    Ok(between_bridges(
        z.as_slice()?,
        step,
        Limits {
            near,
            far,
            steep,
            min,
            max,
        },
    )
    .map(|v| v.into_pyarray(py)))
}

#[cfg(test)]
mod tests {
    use super::*;

    const LIM: Limits = Limits {
        near: 14.0,
        far: 40.0,
        steep: 0.15,
        min: 0.3,
        max: 8.0,
    };

    /// A road of n samples 2 m apart on the grade g, its first a and last b samples down an embankment of 1 in 2.
    fn road(n: usize, g: f64, a: usize, b: usize) -> Vec<f64> {
        (0..n)
            .map(|i| {
                let down = (a.saturating_sub(i)).max((i + b + 1).saturating_sub(n));
                50.0 + g * 2.0 * i as f64 - down as f64
            })
            .collect()
    }

    #[test]
    fn both_embankments_are_filled_to_the_road_between_them() {
        for g in [0.0, 0.05, -0.05] {
            let out = between_bridges(&road(22, g, 4, 5), 2.0, LIM).unwrap();
            for (i, v) in out.iter().enumerate() {
                assert!(
                    (v - (50.0 + g * 2.0 * i as f64)).abs() < 1e-9,
                    "{g} {i} {v}"
                );
            }
        }
    }

    #[test]
    fn a_level_end_stays_beside_the_others_embankment() {
        let z = road(20, 0.0, 0, 5);
        let out = between_bridges(&z, 2.0, LIM).unwrap();
        assert!(out.iter().all(|v| (v - 50.0).abs() < 1e-9), "{out:?}");
    }

    #[test]
    fn the_same_from_either_end() {
        let z = road(23, 0.03, 5, 3);
        let mut back = z.clone();
        back.reverse();
        let mut out = between_bridges(&back, 2.0, LIM).unwrap();
        out.reverse();
        let fwd = between_bridges(&z, 2.0, LIM).unwrap();
        assert!(fwd.iter().zip(&out).all(|(a, b)| (a - b).abs() < 1e-9));
    }

    #[test]
    fn long_and_very_short_roads_are_left_alone() {
        assert!(between_bridges(&road(28, 0.0, 4, 4), 2.0, LIM).is_none());
        assert!(between_bridges(&road(14, 0.0, 4, 4), 2.0, LIM).is_none());
        assert!(between_bridges(&[], 2.0, LIM).is_none());
        assert!(between_bridges(&[f64::NAN; 22], 2.0, LIM).is_none());
    }

    #[test]
    fn an_even_steep_road_is_no_embankment() {
        let z = road(22, 0.2, 0, 0);
        assert_eq!(between_bridges(&z, 2.0, LIM).unwrap(), z);
    }
}
