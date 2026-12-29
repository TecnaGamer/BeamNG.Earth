//! Weighted directions of consecutive OSM ring edges.
use crate::dm::Dm;
use crate::dmmatmul::new_array;
use numpy::{PyArray1, PyArray2, PyArrayMethods, PyUntypedArrayMethods};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PySlice};

type Obj<'py> = Bound<'py, PyAny>;

// Match np.roll(..., -1) - p including the last-to-first segment. Each
// vertex is read once, with no rolled copy or intermediate delta matrix.
fn project(points: &[[f64; 2]], angles: &mut [f64], lengths: &mut Vec<f64>) -> Option<()> {
    let mut start = *points.first()?;
    for (angle, &end) in angles
        .iter_mut()
        .zip(points[1..].iter().chain(&points[..1]))
    {
        let dx = end[0] - start[0];
        let dy = end[1] - start[1];
        // Leave infinities, invalid subtractions and potential degree
        // conversion underflows to the original NumPy error policy.
        if [dx, dy]
            .iter()
            .any(|x| *x != 0. && !(1e-140..=1e140).contains(&x.abs()))
        {
            return None;
        }
        lengths.push(dx.dhypot(dy));
        *angle = dy.datan2(dx) * (180. / std::f64::consts::PI);
        start = end;
    }
    Some(())
}

fn ordinary<'py>(
    api: &Bound<'py, PyModule>,
    host: &Obj<'py>,
    p: &Obj<'py>,
) -> Option<(Obj<'py>, Obj<'py>)> {
    let points = p.cast_exact::<PyArray2<f64>>().ok()?;
    let n = points.shape()[0];
    if n == 0 || points.shape()[1] != 2 || !points.is_aligned() || !points.is_c_contiguous() {
        return None;
    }
    let dnp = host.getattr("dnp").ok()?;
    if !dnp.getattr("hypot").ok()?.is(&api.getattr("_hypot").ok()?)
        || !dnp
            .getattr("arctan2")
            .ok()?
            .is(&api.getattr("_arctan2").ok()?)
    {
        return None;
    }
    let py = api.py();
    // np.degrees owns its output, dnp.hypot returns a Rust-backed array.
    let angles = new_array::<f64>(py, &[n], true).ok()?;
    let mut lengths = Vec::new();
    lengths.try_reserve_exact(n).ok()?;
    {
        let read = points.try_readonly().ok()?;
        let mut write = angles.try_readwrite().ok()?;
        project(
            read.as_slice().ok()?.as_chunks::<2>().0,
            write.as_slice_mut().ok()?,
            &mut lengths,
        )?;
    }
    Some((
        angles.into_any(),
        PyArray1::from_vec(py, lengths).into_any(),
    ))
}

#[pyfunction(pass_module)]
pub(super) fn _edge_histogram<'py>(
    api: &Bound<'py, PyModule>,
    points_xy: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = api.py();
    let host = api.getattr("_host")?;
    let np = host.getattr("np")?;
    let p = np.call_method1("asarray", (points_xy, np.getattr("float64")?))?;
    if let Some(args) = ordinary(api, &host, &p) {
        return host.call_method1("_angle_histogram", args);
    }
    let kwargs = PyDict::new(py);
    kwargs.set_item("axis", 0)?;
    let d = np.call_method("roll", (&p, -1), Some(&kwargs))?.sub(&p)?;
    let all = py.get_type::<PySlice>().call1((py.None(),))?;
    let column = |i: i32| d.get_item((&all, i));
    let lengths = host
        .getattr("dnp")?
        .call_method1("hypot", (column(0)?, column(1)?))?;
    let radians = host
        .getattr("dnp")?
        .call_method1("arctan2", (column(1)?, column(0)?))?;
    let angles = np.call_method1("degrees", (radians,))?;
    host.call_method1("_angle_histogram", (angles, lengths))
}
