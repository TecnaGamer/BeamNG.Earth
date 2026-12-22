//! Evaluate a spherical harmonic expansion and its first derivatives.
//! Row sums are independent of radius. For MSL heights only the radial
//! powers change after computing the geoid, not the Legendre recursion.
use super::wgs84::{A, B, E2, GM};
use crate::{
    devctx::pairwise,
    dmmatmul::{ad, dm_matmul, dot1, mu},
    py_hypot,
};
use libm::{atan2, cos, pow, sin};
use numpy::{
    PyArray1, PyReadonlyArray1, PyReadonlyArray2, PyReadonlyArray3, PyUntypedArrayMethods,
};
use pyo3::{
    exceptions::{PyValueError, PyZeroDivisionError},
    prelude::*,
    types::PyDict,
};

#[derive(Clone, Copy)]
struct Direction {
    radius: f64,
    t: f64,
    u: f64,
}

impl Direction {
    fn new(x: f64, y: f64, z: f64) -> Option<Self> {
        let p = py_hypot(x, y);
        let radius = py_hypot(p, z);
        if radius == 0. {
            return None;
        }
        Some(Self {
            radius,
            t: z / radius,
            u: p / radius,
        })
    }
}

// Separate contiguous terms let us use the same dot-product order as
// dnp.matmul, including the left-to-right rule for fewer than nine rows.
struct Terms {
    potential: Vec<f64>,
    longitude: Vec<f64>,
    latitude: Vec<f64>,
    zonal: Vec<f64>,
    zonal_derivative: Vec<f64>,
    powers: Vec<f64>,
    correction: f64,
}

impl Terms {
    fn from_sums(rows: &[f64], cols: usize, zon: &[f64], zonal: &[f64], lam: f64) -> Self {
        let n = rows.len() / (2 * cols);
        let mut potential = Vec::with_capacity(n);
        let mut longitude = Vec::with_capacity(n);
        let mut latitude = Vec::with_capacity(n);
        let mut powers = Vec::with_capacity(n);
        let (cl, sl) = (cos(lam), sin(lam));
        for degree in rows.chunks_exact(2 * cols) {
            let (c, s) = degree.split_at(cols);
            potential.push(c[0] + s[1]);
            longitude.push(c[3] - s[2]);
            latitude.push(-(cl * (c[4] + s[6]) + sl * (c[5] - s[7])));
            if cols == 10 {
                powers.push(c[8] + s[9]);
            }
        }
        // NumPy sum has an initial +0, including for a missing correction.
        let correction = 0. + pairwise(&powers);
        powers.resize(n, 0.);

        let mut normal = Vec::with_capacity(zon.len() / 2);
        let mut derivative = Vec::with_capacity(zon.len() / 2);
        for (i, (z, &v)) in zon.chunks_exact(2).zip(zonal).enumerate() {
            let n = i as f64;
            normal.push((n + 1.) * (z[0] * v));
            derivative.push((n * (n + 1.) / 2.).sqrt() * z[1] * v);
        }
        Self {
            potential,
            longitude,
            latitude,
            zonal: normal,
            zonal_derivative: derivative,
            powers,
            correction,
        }
    }

    fn set_radius(&mut self, ratio: f64) {
        for (n, q) in self.powers.iter_mut().enumerate() {
            *q = pow(ratio, n as f64);
        }
    }

    /// Disturbing potential at the reference ellipsoid, and geodetic
    /// latitude there. NGA excludes the mass difference's 1/r term.
    fn surface<E>(
        &mut self,
        d: Direction,
        a: f64,
        gm: f64,
        dot: impl Fn(&[f64], &[f64]) -> Result<f64, E>,
    ) -> Result<(f64, f64), E> {
        let re = A * B / py_hypot(B * d.u, A * d.t);
        self.set_radius(a / re);
        // Keep the scale as the first operand. CPython preserves its NaN
        // sign and payload on x86 when both factors are NaN.
        let t0 = mu(gm / re, dot(&self.powers, &self.potential)?) - (gm - GM) / re;
        Ok((t0, atan2(d.t, d.u * (1. - E2)).to_degrees()))
    }

    /// Consume the potential column as scratch for the radial derivative.
    fn evaluate<E>(
        mut self,
        r: f64,
        a: f64,
        gm: f64,
        dot: impl Fn(&[f64], &[f64]) -> Result<f64, E>,
    ) -> Result<[f64; 6], E> {
        self.set_radius(a / r);
        let gr = gm / r;
        let total = mu(gr, dot(&self.powers, &self.potential)?);
        for (n, v) in self.potential.iter_mut().enumerate() {
            *v *= (n + 1) as f64;
        }
        let qz = &self.powers[..self.zonal.len()];
        Ok([
            total,
            mu(-gr / r, dot(&self.powers, &self.potential)?),
            mu(gr, dot(&self.powers, &self.latitude)?),
            mu(gr, dot(&self.powers, &self.longitude)?),
            mu(-gr / r, dot(qz, &self.zonal)?),
            mu(gr, dot(qz, &self.zonal_derivative)?),
        ])
    }
}

fn zero_radius() -> PyErr {
    PyZeroDivisionError::new_err("float division by zero")
}

#[pyfunction]
fn gravity_radial<'py>(
    model: &Bound<'py, PyAny>,
    lat: &Bound<'py, PyAny>,
    lon: &Bound<'py, PyAny>,
    h: &Bound<'py, PyAny>,
    msl: &Bound<'py, PyAny>,
    ecef: &Bound<'py, PyAny>,
    normal: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let py = model.py();
    // NumPy clipping depends on the caller's latitude dtype. At either
    // pole geodetic east needs a nonzero horizontal radius.
    let lat: f64 = py
        .import("numpy")?
        .call_method1("clip", (lat, -90. + 1e-9, 90. - 1e-9))?
        .extract()?;
    let position = |height: &Bound<'py, PyAny>| -> PyResult<_> {
        let (x, y, z): (f64, f64, f64) = ecef.call1((lat, lon, height))?.extract()?;
        Ok((Direction::new(x, y, z).ok_or_else(zero_radius)?, x, y))
    };
    let (mut d, x, y) = position(h)?;
    let lam = atan2(y, x);
    let mut terms = {
        // _row_sums returns contiguous binary64 arrays for either input
        // precision. Borrow them only until the independent sums are ready.
        let (out, zon): (PyReadonlyArray3<'py, f64>, PyReadonlyArray2<'py, f64>) = model
            .call_method1("_row_sums", (d.t, d.u, lam))?
            .extract()?;
        let zonal: PyReadonlyArray1<'py, f64> = model.getattr("zonal")?.extract()?;
        let cols = out.shape()[2];
        if out.shape()[1] != 2
            || !matches!(cols, 8 | 10)
            || zon.shape()[1] != 2
            || zon.shape()[0] > out.shape()[0]
            || zon.shape()[0] > zonal.len()
        {
            return Err(PyValueError::new_err("inconsistent gravity row sums"));
        }
        Terms::from_sums(
            out.as_slice()?,
            cols,
            zon.as_slice()?,
            zonal.as_slice()?,
            lam,
        )
    };
    let a: f64 = model.getattr("a")?.extract()?;
    let gm: f64 = model.getattr("gm")?.extract()?;
    // Near the Earth's centre high powers can overflow. Replay just
    // that reduction through the checked Rust kernel so NumPy seterr,
    // callbacks and error ordering stay observable.
    let dot = |x: &[f64], y: &[f64]| -> PyResult<f64> {
        let value = dot1(x, y);
        if value.is_finite() {
            return Ok(value);
        }
        let x = PyArray1::from_slice(py, x);
        let y = PyArray1::from_slice(py, y);
        dm_matmul(py, x.into_any(), y.into_any(), None, None)?.extract()
    };
    let (potential, lat_e) = terms.surface(d, a, gm, dot)?;
    let g: f64 = normal.call1((lat_e, 0.))?.extract()?;
    if g == 0. {
        return Err(zero_radius());
    }
    let geoid =
        ad(potential / g, terms.correction) + model.getattr("height_offset")?.extract::<f64>()?;
    // Keep ellipsoidal heights unmodified. For MSL, preserve scalar
    // promotion (a numpy.float32 height adds in single precision).
    let height = if msl.is_truthy()? {
        let height = h.add(geoid)?;
        d = position(&height)?.0;
        height
    } else {
        h.clone()
    };
    let [t, dr, dphi, dlam, ur, uphi] = terms.evaluate(d.radius, a, gm, dot)?;
    let pot = PyDict::new(py);
    pot.set_item("T", t)?;
    pot.set_item("dT_dr", dr)?;
    pot.set_item("dT_dphi", dphi)?;
    pot.set_item("dT_dlam", dlam)?;
    Ok((lat, height, d.radius, d.t, d.u, pot, ur, uphi, geoid)
        .into_pyobject(py)?
        .into_any())
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("GRAVITY_RADIAL_ABI", 1)?;
    m.add_function(wrap_pyfunction!(gravity_radial, m)?)?;
    Ok(())
}
