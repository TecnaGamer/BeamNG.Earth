//! Fully normalised WGS84 C_n0 terms (Heiskanen and Moritz, eq. 2-92).
use super::coefficients::{E2, EP, M_RATIO};
use numpy::PyReadwriteArray1;
use pyo3::prelude::*;

/// Fill degrees 0 through out.len() - 1. Keep the two operations in
/// dnp.power distinct, and preserve alternating signed zeros at underflow.
pub fn fill(out: &mut [f64], q0: f64) {
    let j2 = E2 / 3. * (1. - 2. * M_RATIO * EP / (15. * q0));
    out.fill(0.);
    let Some(c0) = out.first_mut() else { return };
    *c0 = 1.;
    for (n, c) in out.iter_mut().step_by(2).enumerate().skip(1) {
        let sign = if n % 2 == 0 { -1. } else { 1. };
        let power = if n == 2 {
            E2 * E2
        } else {
            libm::pow(E2, n as f64)
        };
        let j = sign * 3. * power / ((2 * n + 1) as f64 * (2 * n + 3) as f64)
            * (1. - n as f64 + (5 * n) as f64 * j2 / E2);
        *c = -j / ((4 * n + 1) as f64).sqrt();
    }
}

#[pyfunction]
pub fn gravity_zonal(mut out: PyReadwriteArray1<'_, f64>, q0: f64) -> PyResult<()> {
    let slice = out.as_slice_mut()?;
    if slice.is_empty() {
        return Err(pyo3::exceptions::PyIndexError::new_err(
            "index 0 is out of bounds for axis 0 with size 0",
        ));
    }
    fill(slice, q0);
    Ok(())
}
