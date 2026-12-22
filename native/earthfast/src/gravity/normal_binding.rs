use super::wgs84::{A, E2, F, M_RATIO};
use super::normal::{self, Domain, GAMMA_E, K};
use numpy::{PyArrayDyn, PyArrayMethods, PyReadonlyArrayDyn};
use pyo3::{
    exceptions::{PyValueError, PyZeroDivisionError},
    prelude::*,
    types::{PyFloat, PyInt},
};

/// Keep common binary64 inputs in the native kernel. A generous safe range
/// excludes subnormals in the squared sine and in 3 h² / a², as well as
/// overflow. Outside it, preserve NumPy's per-operation seterr semantics.
fn ordinary(x: f64, upper: f64) -> bool {
    x == 0. || (1e-100..=upper).contains(&x.abs())
}

fn f64_array<'py>(
    np: &Bound<'py, PyModule>,
    value: &Bound<'py, PyAny>,
) -> PyResult<Option<PyReadonlyArrayDyn<'py, f64>>> {
    if !value.is_exact_instance(&np.getattr("ndarray")?)
        || !value.getattr("dtype")?.getattr("isnative")?.is_truthy()?
        || !value.getattr("flags")?.getattr("aligned")?.is_truthy()?
    {
        return Ok(None);
    }
    Ok(value.extract().ok())
}

fn native<'py>(
    np: &Bound<'py, PyModule>,
    phi: &Bound<'py, PyAny>,
    height: Option<&Bound<'py, PyAny>>,
) -> PyResult<Option<Bound<'py, PyAny>>> {
    let ty = np.getattr("float64")?;
    let good = |x| ordinary(x, std::f64::consts::FRAC_PI_2);
    let safe_height = |z| ordinary(z, 1e100);
    let scalar = match height {
        None => Some(0.),
        Some(v)
            if v.is_exact_instance_of::<PyFloat>()
                || v.is_exact_instance_of::<PyInt>()
                || v.is_exact_instance(&ty) =>
        {
            v.extract::<f64>().ok()
        }
        _ => None,
    };
    if scalar.is_some_and(|z| !safe_height(z)) {
        return Ok(None);
    }
    let calc = |x, z| match height {
        Some(_) => normal::approximate(x, z, |x| x),
        None => normal::gradient(x, A, |x| x),
    };
    if phi.is_exact_instance(&ty) {
        if let Some(z) = scalar {
            let x = phi.extract()?;
            if good(x) {
                return ty.call1((calc(x, z),)).map(Some);
            }
        }
        return Ok(None);
    }

    let Some(a) = f64_array(np, phi)? else {
        return Ok(None);
    };
    let lat = a.as_array();
    if lat.ndim() == 0 || !lat.iter().copied().all(good) {
        return Ok(None);
    }
    // The ordinary array case is a scalar height or one height per latitude.
    // NumPy handles general broadcasting and nonstandard height layouts.
    let heights = match (height, scalar) {
        (Some(z), None) => {
            let Some(h) = f64_array(np, z)? else {
                return Ok(None);
            };
            let v = h.as_array();
            if !v.is_standard_layout()
                || v.shape() != lat.shape()
                || !v.iter().copied().all(safe_height)
            {
                return Ok(None);
            }
            Some(h)
        }
        _ => None,
    };
    // dnp.sin flattens in logical C order, including transposes.
    let out = PyArrayDyn::<f64>::zeros(np.py(), lat.raw_dim(), false);
    {
        let mut buf = out.readwrite();
        let slots = buf.as_slice_mut()?.iter_mut().zip(lat.iter());
        if let Some(h) = heights {
            for ((slot, &x), &z) in slots.zip(h.as_array().iter()) {
                *slot = calc(x, z);
            }
        } else if let Some(z) = scalar {
            for (slot, &x) in slots {
                *slot = calc(x, z);
            }
        }
    }
    Ok(Some(out.into_any()))
}

/// NumPy owns weak-scalar promotion, dtype-specific rounding, broadcasting
/// and warning / callback ordering. Keep operations in evaluation order.
fn evaluate<'py>(
    phi: &Bound<'py, PyAny>,
    height: Option<&Bound<'py, PyAny>>,
    site: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let py = phi.py();
    let np = py.import("numpy")?;
    if let Some(result) = native(&np, phi, height)? {
        return Ok(result);
    }
    let f = |x| PyFloat::new(py, x).into_any();
    let one = 1i32.into_pyobject(py)?.into_any();
    let sine = py.import("dnp")?.call_method1("sin", (phi,))?;
    let s2 = py.import("dnp")?.call_method1("sq", (sine,))?;
    let mul = py.import("operator")?.getattr("mul")?;
    let scale = |x| site.call1((&mul, x, &s2));
    let numerator = f(GAMMA_E).mul(one.add(scale(K)?)?)?;
    let denominator = np.call_method1("sqrt", (one.sub(scale(E2)?)?,))?;
    let surface = numerator.div(denominator)?;
    let correction = || f(1. + F + M_RATIO).sub(f(2. * F).mul(&s2)?);
    match height {
        Some(z) => {
            let h = np.call_method1("asarray", (z, np.getattr("float64")?))?;
            let linear = one.sub(f(2. / A).mul(correction()?)?.mul(&h)?)?;
            let quadratic = 3i32
                .into_pyobject(py)?
                .into_any()
                .mul(&h)?
                .mul(&h)?
                .div(A * A)?;
            surface.mul(linear.add(quadratic)?)
        }
        None => (-2i32)
            .into_pyobject(py)?
            .into_any()
            .mul(surface)?
            .div(A)?
            .mul(correction()?),
    }
}

#[pyfunction]
pub fn gravity_normal<'py>(
    phi: &Bound<'py, PyAny>,
    h: &Bound<'py, PyAny>,
    site: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    evaluate(phi, Some(h), site)
}

#[pyfunction]
pub fn gravity_gradient<'py>(
    phi: &Bound<'py, PyAny>,
    site: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    evaluate(phi, None, site)
}

/// A Python float is the production series input. For array arguments the
/// first series mutates the caller's view, even on some failing calls.
/// Invoke the in-place numeric slots so NumPy also handles aliasing.
fn series<'py>(
    x: &Bound<'py, PyAny>,
    square_site: &Bound<'py, PyAny>,
    update_site: Option<&Bound<'py, PyAny>>,
) -> PyResult<Bound<'py, PyAny>> {
    let py = x.py();
    if x.is_exact_instance_of::<PyFloat>() {
        let x = x.extract()?;
        let value = if update_site.is_none() {
            normal::qp_series(x)
        } else {
            normal::q_series(x)
        };
        return Ok(PyFloat::new(py, value).into_any());
    }
    let op = py.import("operator")?;
    let x2 = square_site.call1((op.getattr("mul")?, x, x))?;
    let iadd = op.getattr("iadd")?;
    let imul = op.getattr("imul")?;
    let power = py.import("dnp")?.getattr("power")?;
    let mut term = x.clone();
    let mut sum = PyFloat::new(py, 0.).into_any();
    for k in 1i32..40 {
        let scale = if let Some(site) = update_site {
            term = site.call1((&imul, &term, &x2))?;
            2 * k
        } else {
            term = power.call1((&x2, k))?;
            6
        };
        let signed = if k % 2 == 0 { -scale } else { scale };
        let num = signed.into_pyobject(py)?.into_any().mul(&term)?;
        let delta = num.div((2 * k + 1) * (2 * k + 3))?;
        sum = iadd.call1((&sum, delta))?;
    }
    Ok(sum)
}

#[pyfunction]
pub fn gravity_q<'py>(
    x: &Bound<'py, PyAny>,
    square_site: &Bound<'py, PyAny>,
    update_site: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    series(x, square_site, Some(update_site))
}

#[pyfunction]
pub fn gravity_qp<'py>(
    x: &Bound<'py, PyAny>,
    square_site: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    series(x, square_site, None)
}

fn error(domain: Domain) -> PyErr {
    match domain {
        Domain::NegativeRoot => PyValueError::new_err("math domain error"),
        Domain::ZeroDivision => PyZeroDivisionError::new_err("float division by zero"),
    }
}

#[pyfunction]
pub fn gravity_exact<'py>(
    py: Python<'py>,
    x: f64,
    y: f64,
    z: f64,
    q0: f64,
    phi: Option<f64>,
) -> PyResult<Bound<'py, PyAny>> {
    let ecef = [x, y, z];
    match phi {
        Some(a) => Ok(normal::vector(ecef, a, q0)
            .map_err(error)?
            .into_pyobject(py)?
            .into_any()),
        None => Ok(normal::magnitude(ecef, q0)
            .map_err(error)?
            .into_pyobject(py)?
            .into_any()),
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("GRAVITY_NORMAL_ABI", 1)?;
    m.add_function(wrap_pyfunction!(gravity_normal, m)?)?;
    m.add_function(wrap_pyfunction!(gravity_gradient, m)?)?;
    m.add_function(wrap_pyfunction!(gravity_q, m)?)?;
    m.add_function(wrap_pyfunction!(gravity_qp, m)?)?;
    m.add_function(wrap_pyfunction!(gravity_exact, m)?)?;
    Ok(())
}
