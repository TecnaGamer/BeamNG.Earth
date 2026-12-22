//! A road's height profile that keeps the land's own crests and dips where a road of its class could have them
//! (grading.road_profile, BNE_ROAD_LIDAR).
//!
//! The lidar holds the real road to a few centimetres, so a short smoothing follows it closely: 5 cm off on a hilly
//! primary road where the long one, made for coarse elevation, was 38 cm off. But next to a bridge, at a junction or
//! under a deck the elevation holds things no road does (an abutment's face, a kerb, the edge of the road below), and
//! the short smoothing drives over each. A road is built to its speed: its crests and dips are never tighter than a
//! curvature that goes with it. Where the short profile bends more than that, the long one stands in, eased from one to
//! the other over the long smoothing's own length.

use numpy::{IntoPyArray, PyArray1, PyReadonlyArray1};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

/// How much of the short profile each sample keeps (1: all): none within `hold` samples of a bend tighter than kmax
/// (1/m), all of it `ease` samples further on.
fn keep(zs: &[f64], step: f64, kmax: f64, hold: usize, ease: usize) -> Vec<f64> {
    let n = zs.len();
    // (the curvature over a base of 4 m at the least, or the metre noise of a 2 m step is all there is)
    let b = ((4.0 / step).round_ties_even() as usize).max(1);
    let mut far = vec![usize::MAX; n]; // samples to the nearest tight bend
    for i in b..n.saturating_sub(b) {
        let base = b as f64 * step;
        let k = (zs[i - b] - 2.0 * zs[i] + zs[i + b]) / (base * base);
        if !(k.abs() <= kmax) {
            far[i] = 0;
        }
    }
    for i in 1..n {
        far[i] = far[i].min(far[i - 1].saturating_add(1));
    }
    for i in (0..n.saturating_sub(1)).rev() {
        far[i] = far[i].min(far[i + 1].saturating_add(1));
    }
    far.iter().map(|&d| {
        let t = (d.saturating_sub(hold) as f64 / ease.max(1) as f64).min(1.0);
        t * t * (3.0 - 2.0 * t)
    }).collect()
}

pub(crate) fn follow_core(z: &[f64], step: f64, short: (usize, f64), long: (usize, f64), kmax: f64) -> Vec<f64> {
    let smooth = |(half, sigma): (usize, f64)| {
        let m = if half >= 1 { crate::median_core(z, half) } else { z.to_vec() };
        crate::smooth_core(&m, step, sigma)
    };
    let (zs, zl) = (smooth(short), smooth(long));
    let span = (long.1 / step).round_ties_even() as usize;
    keep(&zs, step, kmax, span, span).iter().zip(zs.iter().zip(&zl)).map(|(w, (s, l))| l + (s - l) * w).collect()
}

/// The profile of heights z (n,) sampled every step m: short and long are (the running median's half width in samples,
/// the Gaussian's sigma in m), kmax the tightest crest or dip (1/m) of a road of this class.
#[pyfunction]
fn follow_profile<'py>(py: Python<'py>, z: PyReadonlyArray1<'py, f64>, step: f64, short: (usize, f64),
                       long: (usize, f64), kmax: f64) -> PyResult<Bound<'py, PyArray1<f64>>> {
    if !(step > 0.0) || !(kmax > 0.0) {
        return Err(PyValueError::new_err("follow_profile: step and kmax above 0"));
    }
    let z: Vec<f64> = z.as_array().iter().copied().collect();
    Ok(follow_core(&z, step, short, long, kmax).into_pyarray(py))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(follow_profile, m)?)
}

#[cfg(test)]
mod tests {
    use super::*;

    const SHORT: (usize, f64) = (2, 6.0);
    const LONG: (usize, f64) = (6, 20.0);

    fn hill(at: f64, wide: f64, high: f64) -> impl Fn(usize) -> f64 {
        move |i| {
            let t = (i as f64 * 2.0 - at) / wide;
            high / (1.0 + t * t)
        }
    }

    /// A real crest 1.5 m high and about 100 m across stays; the long smoothing alone took a fifth of it.
    #[test]
    fn a_roads_own_crest_stays() {
        let z: Vec<f64> = (0..300).map(hill(300.0, 50.0, 1.5)).collect();
        let got = follow_core(&z, 2.0, SHORT, LONG, 0.0035);
        assert!((got[150] - 1.5).abs() < 0.05, "{}", got[150]);
        assert!(crate::smooth_core(&z, 2.0, 20.0)[150] < 1.3);
    }

    /// A step of 1 m (the edge of something that is not the road) is crossed as gently as the long smoothing crosses
    /// it, and 200 m away the road follows its own shape again.
    #[test]
    fn a_step_no_road_has_is_crossed_gently() {
        let far = hill(120.0, 30.0, 0.4);
        let z: Vec<f64> = (0..400).map(|i| if i < 250 { far(i) } else { far(i) + 1.0 }).collect();
        let got = follow_core(&z, 2.0, SHORT, LONG, 0.0035);
        let bend = |v: &[f64], i: usize| ((v[i - 2] - 2.0 * v[i] + v[i + 2]) / 16.0).abs();
        let worst = (200..300).map(|i| bend(&got, i)).fold(0.0, f64::max);
        assert!(worst < 0.0035, "{worst}");
        let short = crate::smooth_core(&crate::median_core(&z, 2), 2.0, 6.0);
        assert!((got[60] - short[60]).abs() < 1e-12);
    }
}
