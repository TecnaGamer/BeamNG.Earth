//! Avoid three broadcast arrays and three output arrays for single points.
pub(super) mod core;
use super::frame_of;
use core::Point;
use numpy::ndarray::ArrayViewD;
use numpy::{PyArrayDyn, PyArrayMethods, PyReadonlyArray1, PyReadonlyArray2, PyReadonlyArrayDyn};
use pyo3::{exceptions::PyValueError, prelude::*, types::PyFloat};

type View<'a> = ArrayViewD<'a, f64>;

// Only traverse the outer dimensions dynamically. A row often represents
// a whole east or north scan with the other two inputs held constant.
fn transform_rows(
    a: View<'_>,
    b: View<'_>,
    c: View<'_>,
    (x, y, z): (&mut [f64], &mut [f64], &mut [f64]),
    one: impl Fn(f64, f64, f64) -> Point,
) {
    if a.is_empty() {
        return;
    }
    let mut offset = 0;
    for ((a, b), c) in a.rows().into_iter().zip(b.rows()).zip(c.rows()) {
        let w = a.len();
        let (x, y, z) = (
            &mut x[offset..offset + w],
            &mut y[offset..offset + w],
            &mut z[offset..offset + w],
        );
        offset += w;
        assert_eq!(w, b.len());
        assert_eq!(w, c.len());

        if let (Some(a), [0], [0]) = (a.as_slice(), b.strides(), c.strides()) {
            assert_eq!(a.len(), w);
            let (b, c) = (b[0], c[0]);
            for i in 0..w {
                (x[i], y[i], z[i]) = one(a[i], b, c);
            }
        } else if let (Some(b), [0], [0]) = (b.as_slice(), a.strides(), c.strides()) {
            assert_eq!(b.len(), w);
            let (a, c) = (a[0], c[0]);
            for i in 0..w {
                (x[i], y[i], z[i]) = one(a, b[i], c);
            }
        } else {
            for i in 0..w {
                (x[i], y[i], z[i]) = one(a[i], b[i], c[i]);
            }
        }
    }
}

#[pyfunction]
fn geo_point(
    kernel: &str,
    a: f64,
    b: f64,
    c: f64,
    origin: PyReadonlyArray1<'_, f64>,
    rot: PyReadonlyArray2<'_, f64>,
) -> PyResult<Point> {
    let (o, r) = frame_of(&origin, &rot)?;
    Ok(match kernel {
        "geodetic_to_enu" => super::g2e_one(a, b, c, &o, &r),
        "enu_to_geodetic" => super::e2g_one(a, b, c, &o, &r),
        "enu_to_ecef" => core::to_ecef(a, b, c, &o, &r),
        "ecef_to_enu" => core::to_enu(a, b, c, &o, &r),
        _ => return Err(PyValueError::new_err("unknown geodesy transform")),
    })
}

type Results<'py> = (Bound<'py, PyAny>, Bound<'py, PyAny>, Bound<'py, PyAny>);

// Outside world-coordinate magnitudes NumPy may signal under/overflow.
// Preserve its per-operation warning and seterr behaviour for those values.
fn ordinary(x: f64) -> bool {
    x == 0.0 || (1e-100..=1e100).contains(&x.abs())
}

fn ordinary_view(v: &View<'_>) -> bool {
    // A scalar height may broadcast to the entire grid.
    if v.strides().iter().all(|&s| s == 0) {
        return v.first().is_none_or(|&x| ordinary(x));
    }
    if let Some(values) = v.as_slice() {
        // A non-short-circuit reduction lets LLVM check multiple lanes together.
        return values.iter().fold(true, |ok, &x| ok & ordinary(x));
    }
    v.iter().all(|&x| ordinary(x))
}

fn numeric<'py>(
    to_ecef: bool,
    a: &Bound<'py, PyAny>,
    b: &Bound<'py, PyAny>,
    c: &Bound<'py, PyAny>,
    origin: &Bound<'py, PyAny>,
    rot: &Bound<'py, PyAny>,
) -> PyResult<Option<Results<'py>>> {
    let py = a.py();
    use numpy::{PyArrayDescrMethods, PyUntypedArrayMethods};
    let plain = |v: &Bound<'py, PyAny>| {
        v.is_exact_instance_of::<PyArrayDyn<f64>>()
            && v.cast::<PyArrayDyn<f64>>().is_ok_and(|array| {
                array.is_aligned() && array.dtype().is_native_byteorder() == Some(true)
            })
    };
    if !plain(origin) || !plain(rot) {
        return Ok(None);
    }
    let (Ok(origin), Ok(rot)) = (
        origin.extract::<PyReadonlyArray1<f64>>(),
        rot.extract::<PyReadonlyArray2<f64>>(),
    ) else {
        return Ok(None);
    };
    let Ok((o, r)) = frame_of(&origin, &rot) else {
        return Ok(None);
    };
    if !o.iter().chain(r.as_flattened()).all(|&v| ordinary(v)) {
        return Ok(None);
    }
    let one = |a, b, c| {
        if to_ecef {
            core::to_ecef(a, b, c, &o, &r)
        } else {
            core::to_enu(a, b, c, &o, &r)
        }
    };
    if !a.is_exact_instance_of::<PyArrayDyn<f64>>() {
        let f64_type = py.import("numpy")?.getattr("float64")?;
        let scalar = |x: &Bound<'py, PyAny>| {
            x.is_exact_instance_of::<PyFloat>() || x.is_exact_instance(&f64_type)
        };
        if scalar(a) && scalar(b) && scalar(c) {
            let (a, b, c) = (a.extract()?, b.extract()?, c.extract()?);
            if ordinary(a) && ordinary(b) && ordinary(c) {
                let (x, y, z) = one(a, b, c);
                return Ok(Some((
                    f64_type.call1((x,))?,
                    f64_type.call1((y,))?,
                    f64_type.call1((z,))?,
                )));
            }
        }
        return Ok(None);
    }
    // Keep NumPy's original allocation order for Fortran and transposed
    // matrices. A constant height can share a single memory location.
    let fixed = c.is_exact_instance_of::<PyFloat>();
    if !plain(a) || !plain(b) || (!fixed && !plain(c)) {
        return Ok(None);
    }
    let (Ok(aa), Ok(bb)) = (
        a.extract::<PyReadonlyArrayDyn<f64>>(),
        b.extract::<PyReadonlyArrayDyn<f64>>(),
    ) else {
        return Ok(None);
    };
    let (a, b) = (aa.as_array(), bb.as_array());
    if a.ndim() == 0
        || a.shape() != b.shape()
        || (a.ndim() > 1 && (!a.is_standard_layout() || !b.is_standard_layout()))
    {
        return Ok(None);
    }
    let (cc, scalar);
    let c = if fixed {
        scalar = numpy::ndarray::arr0(c.extract::<f64>()?);
        scalar
            .broadcast(a.raw_dim())
            .expect("a scalar broadcasts to every shape")
    } else {
        let Ok(array) = c.extract::<PyReadonlyArrayDyn<f64>>() else {
            return Ok(None);
        };
        cc = array;
        cc.as_array()
    };
    if a.shape() != c.shape() || !ordinary_view(&a) || !ordinary_view(&b) || !ordinary_view(&c) {
        return Ok(None);
    }
    // Native result arrays are the owners, including for zero-sized axes.
    let empty = || PyArrayDyn::<f64>::zeros(py, a.raw_dim(), false);
    let (x, y, z) = (empty(), empty(), empty());
    {
        let (mut x, mut y, mut z) = (x.try_readwrite()?, y.try_readwrite()?, z.try_readwrite()?);
        let out = (x.as_slice_mut()?, y.as_slice_mut()?, z.as_slice_mut()?);
        super::release(py, a.len().saturating_mul(9), || {
            transform_rows(a, b, c, out, one)
        });
    }
    Ok(Some((x.into_any(), y.into_any(), z.into_any())))
}

/// Do not eagerly convert the inputs to float64. Each operator participates
/// in dtype promotion and may raise, before subsequent inputs are evaluated.
#[pyfunction]
fn geo_linear<'py>(
    to_ecef: bool,
    frame_type: &Bound<'py, PyAny>,
    frame: &Bound<'py, PyAny>,
    a: &Bound<'py, PyAny>,
    b: &Bound<'py, PyAny>,
    c: &Bound<'py, PyAny>,
) -> PyResult<Results<'py>> {
    if to_ecef {
        let r = frame.getattr("rot")?;
        let o = frame.getattr("origin")?;
        if let Some(out) = numeric(true, a, b, c, &o, &r)? {
            return Ok(out);
        }
        let axis = |i: usize| {
            o.get_item(i)?
                .add(r.get_item((0, i))?.mul(a)?)?
                .add(r.get_item((1, i))?.mul(b)?)?
                .add(r.get_item((2, i))?.mul(c)?)
        };
        return Ok((axis(0)?, axis(1)?, axis(2)?));
    }
    let o = frame.getattr("origin")?;
    // Overridden accessors on a frame subclass must observe all three
    // subtractions before the first rotation lookup.
    if frame.is_exact_instance(frame_type) {
        if let Ok(r) = frame.getattr("rot") {
            if let Some(out) = numeric(false, a, b, c, &o, &r)? {
                return Ok(out);
            }
        }
    }
    let dx = a.sub(o.get_item(0)?)?;
    let dy = b.sub(frame.getattr("origin")?.get_item(1)?)?;
    let dz = c.sub(frame.getattr("origin")?.get_item(2)?)?;
    let r = frame.getattr("rot")?;
    let axis = |i: usize| {
        r.get_item((i, 0))?
            .mul(&dx)?
            .add(r.get_item((i, 1))?.mul(&dy)?)?
            .add(r.get_item((i, 2))?.mul(&dz)?)
    };
    Ok((axis(0)?, axis(1)?, axis(2)?))
}

#[pyfunction]
fn geo_distance(
    lat1: f64,
    lon1: &Bound<'_, PyAny>,
    lat2: f64,
    lon2: &Bound<'_, PyAny>,
) -> PyResult<f64> {
    // Both latitude conversions precede subtraction, even for invalid inputs.
    // Use the original operand types for NumPy integers and narrow floats.
    let distance = core::distance(lat1, lat2, lon2.sub(lon1)?.extract()?);
    if distance.is_nan() {
        return Err(PyValueError::new_err("math domain error"));
    }
    Ok(distance)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("GEO_POINT_ABI", 1)?;
    m.add("GEO_LINEAR_ABI", 1)?;
    m.add_function(wrap_pyfunction!(geo_point, m)?)?;
    m.add_function(wrap_pyfunction!(geo_linear, m)?)?;
    m.add_function(wrap_pyfunction!(geo_distance, m)?)?;
    Ok(())
}
