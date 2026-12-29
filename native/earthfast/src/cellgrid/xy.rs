//! Fractional Web Mercator coordinates. Unlike a cell index, x must not wrap.
use numpy::{PyArray1, PyArrayMethods, PyUntypedArrayMethods};
use pyo3::{intern, prelude::*, types::*};

type Obj<'py> = Bound<'py, PyAny>;

// Keep NumPy's floating point error handling for unusual magnitudes.
fn ordinary(v: f64) -> bool {
    v == 0.0 || (1e-280..=1e6).contains(&v.abs())
}

fn scalar(value: &Obj<'_>) -> Option<f64> {
    if value.is_exact_instance_of::<PyFloat>() || value.is_exact_instance_of::<PyInt>() {
        value.extract::<f64>().ok().filter(|v| ordinary(*v))
    } else {
        None
    }
}

fn longitude(v: f64, n: f64) -> f64 {
    (v / 360.0 + 0.5) * n
}

fn latitude(v: f64, n: f64, limit: f64) -> f64 {
    let phi = v.clamp(-limit, limit).to_radians();
    (0.5 - libm::asinh(libm::tan(phi)) / std::f64::consts::TAU) * n
}

// The preview passes two column views. Consume them in logical order without
// materializing radians, tangent, and inverse hyperbolic sine arrays.
fn vector<'py>(value: &Obj<'py>, project: impl Fn(f64) -> f64) -> Option<Obj<'py>> {
    let a = value.cast_exact::<PyArray1<f64>>().ok()?;
    // Large columns go through the existing vector kernels, which release
    // the GIL and use the server thread budget. Fuse only short footprints.
    if !a.is_aligned() || a.is_empty() || a.len() >= 1024 {
        return None;
    }
    let data = a.try_readonly().ok()?;
    let values = data.as_array();
    let out = PyArray1::<f64>::zeros(value.py(), values.len(), false);
    {
        let mut output = out.try_readwrite().ok()?;
        for (dest, &v) in output.as_slice_mut().ok()?.iter_mut().zip(values.iter()) {
            if !ordinary(v) {
                return None;
            }
            *dest = project(v);
        }
    }
    Some(out.into_any())
}

#[pyfunction]
pub(super) fn cg_tile_xy<'py>(
    cx: &Bound<'py, PyModule>,
    lat: &Obj<'py>,
    lon: &Obj<'py>,
    z: &Obj<'py>,
) -> PyResult<(Obj<'py>, Obj<'py>)> {
    let py = cx.py();
    let power = PyFloat::new(py, 2.0).as_any().pow(z, py.None())?;
    let np = cx.getattr(intern!(py, "np"))?;
    let f64_type = np.getattr(intern!(py, "float64"))?;
    let max = cx.getattr(intern!(py, "MAX_LAT"))?;
    if let (Some(n), Some(limit)) = (scalar(&power), scalar(&max)) {
        if (1.0..=4294967296.0).contains(&n) && (0.0..=86.0).contains(&limit) {
            if let (Some(a), Some(b)) = (scalar(lat), scalar(lon)) {
                return Ok((
                    f64_type.call1((longitude(b, n),))?,
                    f64_type.call1((latitude(a, n, limit),))?,
                ));
            }
            if let (Some(y), Some(x)) = (
                vector(lat, |v| latitude(v, n, limit)),
                vector(lon, |v| longitude(v, n)),
            ) {
                return Ok((x, y));
            }
        }
    }

    // Preserve conversion order, arbitrary shapes and zoom broadcasting.
    let asarray = np.getattr(intern!(py, "asarray"))?;
    let raw = asarray.call1((lat, &f64_type))?;
    let clipped = np.call_method1(intern!(py, "clip"), (raw, max.neg()?, max))?;
    let x = asarray
        .call1((lon, f64_type))?
        .div(360.0)?
        .add(0.5)?
        .mul(&power)?;
    let dnp = cx.getattr(intern!(py, "dnp"))?;
    let radians = np.call_method1(intern!(py, "radians"), (clipped,))?;
    let t = dnp.call_method1(intern!(py, "tan"), (radians,))?;
    let y = dnp
        .call_method1(intern!(py, "arcsinh"), (t,))?
        .div(std::f64::consts::TAU)?;
    Ok((x, PyFloat::new(py, 0.5).as_any().sub(y)?.mul(power)?))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fractional_longitude_is_unwrapped() {
        assert_eq!(longitude(-180., 16384.), 0.);
        assert_eq!(longitude(180., 16384.), 16384.);
        assert_eq!(longitude(270., 16384.), 20480.);
    }

    #[test]
    fn equator_and_polar_limits() {
        let limit = 85.0511287798066;
        assert_eq!(latitude(0., 16384., limit), 8192.);
        assert_eq!(
            latitude(-90., 16384., limit),
            latitude(-limit, 16384., limit)
        );
        assert_eq!(latitude(90., 16384., limit), latitude(limit, 16384., limit));
    }
}
