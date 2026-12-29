//! Model edge directions with deterministic point thinning.
use crate::dmmatmul::array_of;
use numpy::{PyArray1, PyArray2, PyArrayMethods, PyUntypedArrayMethods};
use pyo3::{
    prelude::*,
    types::{PyDict, PyFloat, PyInt, PyList, PySlice},
};
type Obj<'py> = Bound<'py, PyAny>;
pub(super) enum OptionArg<'py> {
    Default,
    Given(Obj<'py>),
}
fn arg<'py>(v: &Obj<'py>) -> PyResult<OptionArg<'py>> {
    Ok(OptionArg::Given(v.clone()))
}

fn simple(p: &Obj<'_>, cutoff: &Obj<'_>) -> Option<(Vec<f64>, Vec<f64>)> {
    if !cutoff.is_exact_instance_of::<PyFloat>() && !cutoff.is_exact_instance_of::<PyInt>() {
        return None;
    }
    let cutoff = cutoff.extract::<f64>().ok()?;
    let arr = p.cast_exact::<PyArray2<f64>>().ok()?;
    if !arr.is_aligned() || arr.shape()[1] != 2 {
        return None;
    }
    let p = arr.try_readonly().ok()?;
    let view = p.as_array();
    // Keep special values and possible subtraction overflow on the NumPy
    // route to preserve warnings, error policy and NaN index selection.
    let mut xy = Vec::new();
    xy.try_reserve_exact(view.nrows()).ok()?;
    for row in view.rows() {
        if !(row[0].abs() < 1e140 && row[1].abs() < 1e140) {
            return None;
        }
        xy.push([row[0], row[1]]);
    }
    drop(p);
    arr.py().detach(|| super::nearest::edges(&xy, cutoff)).ok()
}

#[pyfunction(pass_module,signature=(points_xy,cutoff=OptionArg::Default,max_points=OptionArg::Default),text_signature="(points_xy, cutoff=5.0, max_points=2000)")]
pub(super) fn _knn_edge_histogram<'py>(
    api: &Bound<'py, PyModule>,
    points_xy: &Obj<'py>,
    #[pyo3(from_py_with=arg)] cutoff: OptionArg<'py>,
    #[pyo3(from_py_with=arg)] max_points: OptionArg<'py>,
) -> PyResult<Obj<'py>> {
    let py = api.py();
    let host = api.getattr("_host")?;
    let np = host.getattr("np")?;
    let cutoff = match cutoff {
        OptionArg::Default => PyFloat::new(py, 5.).into_any(),
        OptionArg::Given(x) => x,
    };
    let cap = match max_points {
        OptionArg::Default => 2000i32.into_pyobject(py)?.into_any(),
        OptionArg::Given(x) => x,
    };
    let mut p = np.call_method1("asarray", (points_xy, np.getattr("float64")?))?;
    let n = p.len()?;
    if n.into_pyobject(py)?.gt(&cap)? {
        let idx = np
            .call_method1("linspace", (0, n as isize - 1, cap))?
            .call_method1("astype", (np.getattr("int64")?,))?;
        p = p.get_item(idx)?;
    }
    let empty = || host.call_method1("_angle_histogram", (PyList::empty(py), PyList::empty(py)));
    if p.len()? < 2 {
        return empty();
    }
    let dnp = host.getattr("dnp")?;
    if dnp.getattr("hypot")?.is(&api.getattr("_hypot")?)
        && dnp.getattr("arctan2")?.is(&api.getattr("_arctan2")?)
    {
        if let Some((rad, weights)) = simple(&p, &cutoff) {
            if weights.is_empty() {
                return empty();
            }
            let deg = np.call_method1("degrees", (PyArray1::from_vec(py, rad),))?;
            return host.call_method1(
                "_angle_histogram",
                (deg, array_of(py, &[weights.len()], &weights)?),
            );
        }
    }
    // Nonstandard shapes, overrides and broadcasting retain their NumPy
    // indexing behavior, including the first error and callback arguments.
    let all = py.get_type::<PySlice>().call1((py.None(),))?;
    let diff = p
        .get_item((&all, py.None(), &all))?
        .sub(p.get_item((py.None(), &all, &all))?)?;
    let dist = dnp.call_method1(
        "hypot",
        (
            diff.get_item((&all, &all, 0))?,
            diff.get_item((&all, &all, 1))?,
        ),
    )?;
    np.call_method1("fill_diagonal", (&dist, np.getattr("inf")?))?;
    let kwargs = PyDict::new(py);
    kwargs.set_item("axis", 1)?;
    let nearest = np.call_method("argmin", (&dist,), Some(&kwargs))?;
    let distance = dist.get_item((np.call_method1("arange", (p.len()?,))?, &nearest))?;
    let keep = distance.rich_compare(cutoff, pyo3::basic::CompareOp::Le)?;
    if !keep.call_method0("any")?.is_truthy()? {
        return empty();
    }
    let delta = p
        .get_item(nearest.get_item(&keep)?)?
        .sub(p.get_item(&keep)?)?;
    let rad = dnp.call_method1(
        "arctan2",
        (delta.get_item((&all, 1))?, delta.get_item((&all, 0))?),
    )?;
    host.call_method1(
        "_angle_histogram",
        (
            np.call_method1("degrees", (rad,))?,
            distance.get_item(keep)?,
        ),
    )
}
