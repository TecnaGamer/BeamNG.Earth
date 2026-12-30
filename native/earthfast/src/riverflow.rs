//! The pieces of a planned river, with the mod's keys.
mod core;
use self::core::View;
use crate::host::pyjson::{push_f64, round_py};
use numpy::{AllowTypeChange, PyArrayLike1, PyArrayLike2};
use pyo3::{
    exceptions::PyValueError,
    prelude::*,
    types::{PyBytes, PyTuple},
};

type Object<'py> = Bound<'py, PyAny>;
type Node = (f64, f64, f64, f64, f64);
type NodeRow<'py> = (String, Bound<'py, PyTuple>);

fn invalid() -> PyErr {
    PyValueError::new_err("invalid river shape or piece size")
}

fn axis<'py, T: numpy::Element + Copy + for<'a> FromPyObject<'a, 'py> + 'py>(
    a: &Object<'py>,
    n: usize,
) -> PyResult<Vec<T>> {
    let v = a.extract::<PyArrayLike1<'_, T, AllowTypeChange>>()?;
    let v = v.as_array();
    if v.len() != n {
        return Err(invalid());
    }
    Ok(v.iter().copied().collect())
}

fn xy(a: &Object<'_>) -> PyResult<Vec<core::Point>> {
    let p = a.extract::<PyArrayLike2<'_, f64, AllowTypeChange>>()?;
    let p = p.as_array();
    if p.ncols() != 2 {
        return Err(invalid());
    }
    Ok(p.rows().into_iter().map(|row| [row[0], row[1]]).collect())
}

#[pyfunction]
fn river_piece_rows<'py>(
    py: Python<'py>,
    rv: &Object<'py>,
    player: (f64, f64, f64, f64),
    digest: &Object<'py>,
) -> PyResult<Vec<NodeRow<'py>>> {
    let (x, y, radius, piece) = player;
    if !(piece > 0.) {
        return Err(invalid());
    }
    let view = View {
        x,
        y,
        radius,
        piece,
    };
    let pts = xy(&rv.get_item("pts")?)?;
    let n = pts.len();
    let wet = axis::<bool>(&rv.get_item("wet")?, n)?;
    let into = axis::<bool>(&rv.get_item("into")?, n)?;
    let spans = view.spans(&pts, &wet, &into, libm::hypot);
    if spans.is_empty() {
        return Ok(Vec::new());
    }
    let centre = xy(&rv.get_item("centre")?)?;
    if centre.len() != n {
        return Err(invalid());
    }
    let z = axis::<f64>(&rv.get_item("z")?, n)?;
    let width = axis::<f64>(&rv.get_item("width")?, n)?;
    let depth = axis::<f64>(&rv.get_item("depth")?, n)?;
    // Existing content keys use the standard library SHA-1 implementation.
    let prefix = |data: &[u8], len: usize| -> PyResult<String> {
        let hash = digest
            .call1((PyBytes::new(py, data),))?
            .call_method0("hexdigest")?;
        Ok(hash
            .extract::<String>()?
            .get(..len)
            .ok_or_else(invalid)?
            .to_owned())
    };
    let ids = rv.get_item("ids")?.extract::<Vec<String>>()?;
    let base = prefix(ids.join("|").as_bytes(), 10)?;
    let mut result = Vec::with_capacity(spans.len());
    for s in spans {
        let nodes: Vec<_> = (s.start..=s.end)
            .map(|k| [centre[k][0], centre[k][1], z[k], width[k], depth[k]])
            .collect();
        let sig = prefix(&core::node_text(&nodes, round_py, push_f64), 6)?;
        let key = format!("R{base}_{}_{}_{}_{sig}", s.x, s.y, s.start);
        let values = PyTuple::new(py, nodes.into_iter().map(|[x, y, z, w, d]| (x, y, z, w, d)))?;
        result.push((key, values));
    }
    Ok(result)
}

#[pyfunction]
fn river_node_message(nodes: Vec<Node>) -> Vec<core::Node> {
    nodes
        .into_iter()
        .map(|(x, y, z, w, d)| core::message([x, y, z, w, d], round_py))
        .collect()
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("RIVER_FLOW_ABI", 1)?;
    m.add_function(wrap_pyfunction!(river_piece_rows, m)?)?;
    m.add_function(wrap_pyfunction!(river_node_message, m)?)
}
