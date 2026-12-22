//! River planning and assembly. The map cells, DEM and geometry providers
//! are shared host objects. Keep their request order and the mod's keys.
mod core;
use self::core::{Rules, View};
use crate::host::pyjson::{push_f64, round_py};
use numpy::{ndarray::Array2, AllowTypeChange, IntoPyArray, PyArrayLike1, PyArrayLike2};
use pyo3::{
    exceptions::PyValueError,
    prelude::*,
    types::{PyBytes, PyDict, PyList, PyString, PyTuple},
};
use std::collections::{HashMap, HashSet};

type Object<'py> = Bound<'py, PyAny>;
type Way<'py> = (String, &'static str, Object<'py>);
type Node = (f64, f64, f64, f64, f64);
type NodeRow<'py> = (String, Bound<'py, PyTuple>);
type Callbacks<'py> = (
    Object<'py>,
    Object<'py>,
    Object<'py>,
    Object<'py>,
    Object<'py>,
);
type Sources<'py> = (
    Object<'py>,
    Object<'py>,
    Object<'py>,
    Object<'py>,
    Object<'py>,
    Object<'py>,
);

fn invalid() -> PyErr {
    PyValueError::new_err("invalid river shape or piece size")
}

fn tag_hidden(tag: &Object<'_>, decode: &Object<'_>) -> PyResult<bool> {
    let Ok(s) = tag.cast::<PyString>() else {
        return Ok(false);
    };
    let t = s.to_str()?;
    if !t.contains("\"tunnel\"") && !t.contains("\"location\"") {
        return Ok(false);
    }
    let tags = match decode.call1((tag,)) {
        Ok(d) => d,
        Err(e) if e.is_instance_of::<PyValueError>(tag.py()) => return Ok(false),
        Err(e) => return Err(e),
    };
    let Ok(d) = tags.cast::<PyDict>() else {
        return Ok(false);
    };
    let value = |key: &str| -> PyResult<String> {
        Ok(match d.get_item(key)? {
            Some(v) => v.str()?.to_str()?.to_owned(),
            None => String::new(),
        })
    };
    Ok(core::underground(&value("tunnel")?, &value("location")?))
}

#[pyfunction]
fn river_hidden(tag: &Object<'_>, decode: &Object<'_>) -> PyResult<bool> {
    tag_hidden(tag, decode)
}

#[pyfunction]
fn river_kind(
    sub: &str,
    class: &str,
    subtypes: Vec<String>,
    skip: Vec<String>,
) -> Option<&'static str> {
    Rules { subtypes, skip }.kind(sub, class)
}

fn gather<'py>(
    keys: &Object<'py>,
    cell: &Object<'py>,
    rules: &Rules,
    decode: &Object<'py>,
) -> PyResult<Vec<Way<'py>>> {
    // flatnonzero supplied a NumPy platform index to Features.parts.
    let index_type = keys.py().import("numpy")?.getattr("intp")?;
    let mut seen = HashSet::new();
    let mut out = Vec::new();
    for key in keys.try_iter()? {
        let f = cell.call1((key?,))?;
        if f.is_none() {
            continue;
        }
        let codes = f
            .getattr("kind")?
            .extract::<PyArrayLike1<'_, i64, AllowTypeChange>>()?;
        let kinds = codes.as_array();
        if !kinds.iter().any(|&k| k == 2) {
            continue;
        }
        let attrs = f.getattr("attrs")?;
        let sub = attrs.get_item("subtype")?;
        let classes = attrs.call_method1("get", ("class",))?;
        let intermittent = attrs.call_method1("get", ("is_intermittent",))?;
        let tags = attrs.call_method1("get", ("tags",))?;
        for (i, &code) in kinds.iter().enumerate() {
            if code != 2 {
                continue;
            }
            let class = if classes.is_none() {
                String::new()
            } else {
                classes.get_item(i)?.str()?.to_str()?.to_owned()
            };
            let Some(kind) = rules.kind(sub.get_item(i)?.str()?.to_str()?, &class) else {
                continue;
            };
            if (!intermittent.is_none() && intermittent.get_item(i)?.is_truthy()?)
                || (!tags.is_none() && tag_hidden(&tags.get_item(i)?, decode)?)
            {
                continue;
            }
            let id = f.getattr("ids")?.get_item(i)?.str()?.to_str()?.to_owned();
            if !seen.insert(id.clone()) {
                continue;
            }
            for part in f
                .call_method1("parts", (index_type.call1((i,))?,))?
                .try_iter()?
            {
                for ring in part?.try_iter()? {
                    let line = ring?;
                    if line.len()? < 2 {
                        continue;
                    }
                    let a = line.extract::<PyArrayLike2<'_, f64, AllowTypeChange>>()?;
                    out.push((id.clone(), kind, Bound::clone(&a).into_any()));
                }
            }
        }
    }
    Ok(out)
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

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn river_flow_plan<'py>(
    py: Python<'py>,
    frame: &Object<'py>,
    player: (f64, f64, f64, f64),
    providers: Sources<'py>,
    callbacks: Callbacks<'py>,
    bbox: &Object<'py>,
    decode: &Object<'py>,
    classes: (Vec<String>, Vec<String>),
    spacing: HashMap<String, f64>,
) -> PyResult<Vec<Object<'py>>> {
    let (x, y, radius, piece) = player;
    let view = View {
        x,
        y,
        radius,
        piece,
    };
    let (cell, water, dem, outline, levels, clear) = providers;
    let (chains, resample, nodes, confluences, pieces) = callbacks;
    let (subtypes, skip) = classes;
    let corner = |delta: f64| -> PyResult<(f64, f64)> {
        let p = frame.call_method1("enu_to_geodetic", (x + delta, y + delta, 0.))?;
        Ok((p.get_item(0)?.extract()?, p.get_item(1)?.extract()?))
    };
    let (la0, lo0) = corner(-radius)?;
    let (la1, lo1) = corner(radius)?;
    let kw = PyDict::new(py);
    kw.set_item("max_cells", 256)?;
    let keys = match bbox.call((la0, lo0, la1, lo1), Some(&kw)) {
        Ok(k) => k,
        Err(e) if e.is_instance_of::<PyValueError>(py) => return Ok(Vec::new()),
        Err(e) => return Err(e),
    };
    let ways = gather(&keys, &cell, &Rules { subtypes, skip }, decode)?;
    let rivers = PyList::empty(py);
    for row in chains.call1((ways,))?.try_iter()? {
        let (ids, kind, ll) =
            row?.extract::<(Object<'_>, String, PyArrayLike2<'_, f64, AllowTypeChange>)>()?;
        let line = ll.as_array();
        let n = line.nrows();
        if line.ncols() < 2 {
            return Err(invalid());
        }
        let column = |i: usize| line.column(i).to_vec().into_pyarray(py);
        let enu = frame.call_method1(
            "geodetic_to_enu",
            (column(1), column(0), vec![0.; n].into_pyarray(py)),
        )?;
        let east = axis::<f64>(&enu.get_item(0)?, n)?;
        let north = axis::<f64>(&enu.get_item(1)?, n)?;
        let xy: Vec<_> = east.into_iter().zip(north).map(|(a, b)| [a, b]).collect();
        if !view.nearby(&xy, libm::hypot) {
            continue;
        }
        let a = Array2::from_shape_vec((n, 2), xy.into_flattened())
            .map_err(|_| invalid())?
            .into_pyarray(py);
        let step = spacing.get(&kind).ok_or_else(invalid)?;
        let pts = resample.call1((a, *step))?.get_item(0)?;
        rivers.append(nodes.call1((
            frame, ids, kind, pts, &water, &dem, &outline, &levels, &clear,
        ))?)?;
    }
    confluences.call1((&rivers,))?;
    let mut out = Vec::new();
    for river in rivers.iter() {
        for row in pieces.call1((river, x, y, radius))?.try_iter()? {
            out.push(row?);
        }
    }
    Ok(out)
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
    m.add_function(wrap_pyfunction!(river_hidden, m)?)?;
    m.add_function(wrap_pyfunction!(river_kind, m)?)?;
    m.add_function(wrap_pyfunction!(river_flow_plan, m)?)?;
    m.add_function(wrap_pyfunction!(river_piece_rows, m)?)?;
    m.add_function(wrap_pyfunction!(river_node_message, m)?)
}
