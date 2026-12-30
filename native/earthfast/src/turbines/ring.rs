//! Reject farm-sized or self-crossing footprints before computing a tower centre.
use numpy::{IntoPyArray, PyArray1, PyArrayMethods};
use pyo3::{
    exceptions::{PyIndexError, PyKeyError, PyTypeError, PyValueError},
    prelude::*,
    types::PyFloat,
    IntoPyObjectExt,
};
type Point = [f64; 2];
fn side(a: Point, b: Point, c: Point) -> f64 {
    (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
}
fn simple(xy: &[Point]) -> bool {
    for axis in 0..2 {
        let (lo, hi) = xy
            .iter()
            .map(|v| v[axis])
            .fold((f64::INFINITY, f64::NEG_INFINITY), |(lo, hi), v| {
                (lo.min(v), hi.max(v))
            });
        if hi - lo > 100. {
            return false;
        }
    }
    // Non-adjacent edges may not intersect or even touch. Bounding boxes
    // only discard pairs, the oriented area test decides close cases.
    for i in 0..xy.len() - 1 {
        let (a, b) = (xy[i], xy[i + 1]);
        let (dx, dy) = (b[0] - a[0], b[1] - a[1]);
        if (dx * dx + dy * dy).sqrt() < 1e-6 {
            return false;
        }
        let end = xy.len() - 1 - usize::from(i == 0);
        for j in i + 2..end {
            let (c, d) = (xy[j], xy[j + 1]);
            if (0..2).any(|k| {
                a[k].min(b[k]).max(c[k].min(d[k])) > a[k].max(b[k]).min(c[k].max(d[k])) + 1e-9
            }) {
                continue;
            }
            if side(a, b, c) * side(a, b, d) <= 0. && side(c, d, a) * side(c, d, b) <= 0. {
                return false;
            }
        }
    }
    true
}

fn coordinate(x: &Bound<'_, PyAny>) -> PyResult<f64> {
    if let Ok(v) = x.cast_exact::<PyFloat>() {
        return Ok(v.value());
    }
    x.py().get_type::<PyFloat>().call1((x,))?.extract()
}
fn read<'py>(cx: &Bound<'py, PyModule>, el: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
    let py = cx.py();
    let none = || Ok(py.None().into_bound(py));
    let mut ll = Vec::new();
    let mut valid = true;
    for entry in el.get_item("geometry")?.try_iter()? {
        let p = entry?;
        let x = coordinate(&p.get_item("lon")?)?;
        let y = coordinate(&p.get_item("lat")?)?;
        valid &= x.abs() <= 180. && y.abs() <= 85.;
        // Consume even oversized input to preserve late conversion errors.
        if ll.len() <= 512 {
            ll.push([x, y]);
        }
    }
    let n = ll.len();
    if !valid || !(4..=512).contains(&n) || ll.first() != ll.last() {
        return none();
    }
    let np = cx.getattr("np")?;
    // Keep NumPy's exact angle conversion, unwrapping and reduction order.
    let x = ll.iter().map(|v| v[0]).collect::<Vec<_>>().into_pyarray(py);
    let y = ll.iter().map(|v| v[1]).collect::<Vec<_>>().into_pyarray(py);
    let radians = np.call_method1("deg2rad", (x,))?;
    let unwrapped = np.call_method1("unwrap", (radians,))?;
    let lon = np
        .call_method1("rad2deg", (unwrapped,))?
        .cast_into::<PyArray1<f64>>()?;
    for (row, x) in ll.iter_mut().zip(lon.try_readonly()?.as_slice()?) {
        row[0] = *x;
    }
    let angle = cx
        .getattr("math")?
        .call_method1("radians", (y.call_method0("mean")?,))?;
    let scale = [
        111320.
            * cx.getattr("dmath")?
                .call_method1("cos", (angle,))?
                .extract::<f64>()?,
        110540.,
    ];
    let origin = ll[0];
    let xy: Vec<_> = ll
        .iter()
        .map(|v| [(v[0] - origin[0]) * scale[0], (v[1] - origin[1]) * scale[1]])
        .collect();
    if !simple(&xy) {
        return none();
    }
    let mut cross = Vec::with_capacity(n - 1);
    let mut moment = Vec::with_capacity(2 * (n - 1));
    for p in xy.windows(2) {
        let v = p[0][0] * p[1][1] - p[1][0] * p[0][1];
        cross.push(v);
        moment.push((p[0][0] + p[1][0]) * v);
        moment.push((p[0][1] + p[1][1]) * v);
    }
    let area = cross
        .into_pyarray(py)
        .call_method0("sum")?
        .extract::<f64>()?;
    if area.abs() < 0.01 {
        return none();
    }
    let centre = moment
        .into_pyarray(py)
        .reshape([n - 1, 2])?
        .call_method1("sum", (0,))?
        .div(3. * area)?;
    let points = xy
        .into_iter()
        .flatten()
        .collect::<Vec<_>>()
        .into_pyarray(py)
        .reshape([n, 2])?;
    let path = py.import("polygon")?.getattr("Path")?.call1((points,))?;
    let one = centre.call_method1("reshape", (1, 2))?;
    if !path
        .call_method1("contains_points", (one,))?
        .get_item(0)?
        .is_truthy()?
    {
        return none();
    }
    let lat = centre.get_item(1)?.extract::<f64>()? / scale[1] + origin[1];
    let lon = centre.get_item(0)?.extract::<f64>()? / scale[0] + origin[0];
    let ring = ll
        .into_iter()
        .flatten()
        .collect::<Vec<_>>()
        .into_pyarray(py)
        .reshape([n, 2])?;
    (ring, (lat, (lon + 180.).rem_euclid(360.) - 180.)).into_bound_py_any(py)
}

#[pyfunction]
pub(super) fn wt_way_ring<'py>(
    cx: &Bound<'py, PyModule>,
    element: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let py = cx.py();
    match read(cx, element) {
        Err(e)
            if e.is_instance_of::<PyKeyError>(py)
                || e.is_instance_of::<PyValueError>(py)
                || e.is_instance_of::<PyTypeError>(py)
                || e.is_instance_of::<PyIndexError>(py) =>
        {
            Ok(py.None().into_bound(py))
        }
        v => v,
    }
}
