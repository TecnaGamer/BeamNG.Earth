//! Tangent-frame operations at the NumPy boundary. Use geotiles' basis for ordinary binary64 inputs. For other dtypes keep
//! NumPy's promotion, broadcasting, warning and error order at each step.
use crate::geotiles::Frame;
use numpy::{PyArray2, PyArrayMethods};
use pyo3::prelude::*;

#[pyfunction]
fn geo_frame_rotation<'py>(
    lat: &Bound<'py, PyAny>,
    lon: &Bound<'py, PyAny>,
    dnp: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let py = lat.py();
    let np = py.import("numpy")?;
    let f64_type = np.getattr("float64")?;
    if lat.is_exact_instance(&f64_type) && lon.is_exact_instance(&f64_type) {
        let (la, lo) = (lat.extract::<f64>()?, lon.extract::<f64>()?);
        if ordinary(la) && ordinary(lo) {
            let matrix = Frame::rotation(la, lo);
            let result = PyArray2::<f64>::zeros(py, [3, 3], false);
            result
                .try_readwrite()?
                .as_slice_mut()?
                .copy_from_slice(matrix.as_flattened());
            return Ok(result.into_any());
        }
    }
    // A narrow input rounds both the trigonometric values and their
    // products before the float64 basis is constructed.
    let sla = dnp.call_method1("sin", (lat,))?;
    let cla = dnp.call_method1("cos", (lat,))?;
    let slo = dnp.call_method1("sin", (lon,))?;
    let clo = dnp.call_method1("cos", (lon,))?;
    let e = (slo.neg()?, &clo, 0.);
    let n = (sla.neg()?.mul(&clo)?, sla.neg()?.mul(&slo)?, &cla);
    let u = (cla.mul(&clo)?, cla.mul(&slo)?, &sla);
    np.call_method1("array", ((e, n, u),))
}

// Preserve NumPy runtime warnings from products with very small angular inputs.
fn ordinary(x: f64) -> bool {
    x == 0. || (1e-100..=1e100).contains(&x.abs())
}

#[pyfunction]
fn geo_surface_enu<'py>(
    frame: &Bound<'py, PyAny>,
    e: &Bound<'py, PyAny>,
    n: &Bound<'py, PyAny>,
    elev_fn: &Bound<'py, PyAny>,
    unpack: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let coords = frame.call_method1("enu_to_geodetic", (e, n, 0.))?;
    let coords = unpack.call1((coords,))?;
    let lat = coords.get_item(0)?;
    let lon = coords.get_item(1)?;
    let elev = elev_fn.call1((&lat, &lon))?;
    let enu = frame.call_method1("geodetic_to_enu", (&lat, &lon, &elev))?;
    (lat, lon, elev)
        .into_pyobject(frame.py())?
        .into_any()
        .add(enu)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("GEO_FRAME_ABI", 1)?;
    m.add_function(wrap_pyfunction!(geo_frame_rotation, m)?)?;
    m.add_function(wrap_pyfunction!(geo_surface_enu, m)?)?;
    Ok(())
}
