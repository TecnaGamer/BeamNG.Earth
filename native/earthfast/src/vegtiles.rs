//! Terrain projection callbacks and NumPy / Python-list adapters for vegetation tiles.
pub(crate) mod core;
pub(crate) mod geometry;
use geometry::{Probe, Vines};
use numpy::{
    ndarray::Array2, IntoPyArray, PyArray1, PyArray2, PyReadonlyArray1, PyReadonlyArray2,
    PyUntypedArrayMethods,
};
use pyo3::{
    exceptions::PyValueError,
    prelude::*,
    types::{PyList, PyString},
};

type Input<'py, T> = PyReadonlyArray1<'py, T>;
type Array<'py, T> = Bound<'py, PyArray1<T>>;

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("VEG_TILES_ABI", 1)?;
    m.add_function(wrap_pyfunction!(veg_tile_rows, m)?)?;
    m.add_function(wrap_pyfunction!(veg_flat, m)?)?;
    m.add_function(wrap_pyfunction!(veg_nz_used, m)?)?;
    m.add_function(wrap_pyfunction!(veg_tile_groups, m)?)?;
    m.add_function(wrap_pyfunction!(veg_cap, m)?)?;
    m.add_function(wrap_pyfunction!(veg_clearance, m)?)?;
    m.add_function(wrap_pyfunction!(veg_tilt, m)?)?;
    m.add_function(wrap_pyfunction!(veg_sink, m)?)?;
    m.add_function(wrap_pyfunction!(veg_cliffs, m)?)
}

fn check(ok: bool) -> PyResult<()> {
    if !ok {
        return Err(PyValueError::new_err(
            "inconsistent vegetation tile columns",
        ));
    }
    Ok(())
}

#[pyfunction]
fn veg_tile_rows<'py>(
    py: Python<'py>,
    group: Input<'py, i64>,
    base: [Input<'py, f64>; 7],
    tilt: Option<PyReadonlyArray2<'py, f64>>,
    as_json: bool,
) -> PyResult<Bound<'py, PyAny>> {
    let group = group.as_slice()?;
    if let Some(t) = &tilt {
        check(t.is_c_contiguous() && t.shape() == [2, group.len()])?
    }
    let [x, y, z, yaw, scale, h, rank] = &base;
    let cols = core::Columns {
        group,
        base: [
            x.as_slice()?,
            y.as_slice()?,
            z.as_slice()?,
            yaw.as_slice()?,
            scale.as_slice()?,
            h.as_slice()?,
            rank.as_slice()?,
        ],
        tilt: tilt.as_ref().map(|t| t.as_slice()).transpose()?,
    };
    check(cols.validate())?;
    if as_json {
        let text = py.detach(|| cols.json());
        return Ok(PyString::new(py, &text).into_any());
    }
    let rows = PyList::empty(py);
    for (i, &g) in group.iter().enumerate() {
        let row = PyList::empty(py);
        row.append(g)?;
        for value in cols.list_row(i) {
            row.append(value)?
        }
        rows.append(row)?;
    }
    Ok(rows.into_any())
}

#[pyfunction]
fn veg_flat<'py>(py: Python<'py>, rows: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
    if let Ok(text) = rows.cast::<PyString>() {
        return Ok(PyString::new(py, &core::flatten(text.to_str()?)).into_any());
    }
    let out = PyList::empty(py);
    for row in rows.try_iter()? {
        for item in row?.try_iter()? {
            out.append(item?)?
        }
    }
    Ok(out.into_any())
}

#[pyfunction]
fn veg_cap<'py>(
    py: Python<'py>,
    groups: Input<'py, u8>,
    rank: Input<'py, f64>,
    clumps: Vec<u8>,
    limits: [usize; 2],
) -> PyResult<Array<'py, i64>> {
    let (g, r) = (groups.as_slice()?, rank.as_slice()?);
    check(g.len() == r.len())?;
    Ok(py
        .detach(|| core::cap(g, r, &clumps, limits))
        .into_pyarray(py))
}

#[pyfunction]
fn veg_clearance<'py>(
    py: Python<'py>,
    groups: Input<'py, u8>,
    z: Input<'py, f64>,
    raw: Input<'py, f64>,
    rocks: [u8; 2],
    clearance: f64,
) -> PyResult<Option<Array<'py, bool>>> {
    let (g, z, raw) = (groups.as_slice()?, z.as_slice()?, raw.as_slice()?);
    check(g.len() == z.len() && z.len() == raw.len())?;
    Ok(core::graded(g, z, raw, rocks, clearance).map(|v| v.into_pyarray(py)))
}

fn ground<'py>(py: Python<'py>, cb: &Bound<'py, PyAny>, probe: Probe) -> PyResult<Input<'py, f64>> {
    let n = probe.east.len();
    let raw = cb.call1((probe.east.into_pyarray(py), probe.north.into_pyarray(py)))?;
    let z = raw.extract::<Input<'py, f64>>()?;
    check(z.shape() == [n])?;
    Ok(z)
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn veg_tilt<'py>(
    py: Python<'py>,
    groups: Input<'py, u8>,
    yaw: Input<'py, f64>,
    e: Input<'py, f64>,
    n: Input<'py, f64>,
    ids: [u8; 2],
    sizes: [f64; 4],
    cb: &Bound<'py, PyAny>,
) -> PyResult<Option<Bound<'py, PyArray2<f64>>>> {
    let (g, y, e, n) = (
        groups.as_slice()?,
        yaw.as_slice()?,
        e.as_slice()?,
        n.as_slice()?,
    );
    check(g.len() == y.len() && g.len() == e.len() && g.len() == n.len())?;
    let which: Vec<_> = (0..g.len()).filter(|&i| ids.contains(&g[i])).collect();
    if which.is_empty() {
        return Ok(None);
    }
    let [along, seg, width, max] = sizes;
    check(max >= 0.)?;
    let vine = Vines {
        single: ids[1],
        along,
        seg,
        width,
        max,
    };
    let probes = Probe::build(which.iter().copied(), |i| {
        vine.probes(g[i], e[i], n[i], y[i])
    });
    let z = ground(py, cb, probes)?;
    let tilt = vine.tilt(g, &which, z.as_slice()?);
    Ok(Some(
        Array2::from_shape_vec((2, g.len()), tilt)
            .map_err(|err| PyValueError::new_err(err.to_string()))?
            .into_pyarray(py),
    ))
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn veg_sink<'py>(
    py: Python<'py>,
    groups: Input<'py, u8>,
    height: Input<'py, f64>,
    e: Input<'py, f64>,
    n: Input<'py, f64>,
    z: Input<'py, f64>,
    ids: [u8; 2],
    params: [f64; 3],
    cb: &Bound<'py, PyAny>,
) -> PyResult<Option<Array<'py, f64>>> {
    let (g, h, e, n, z) = (
        groups.as_slice()?,
        height.as_slice()?,
        e.as_slice()?,
        n.as_slice()?,
        z.as_slice()?,
    );
    check(g.len() == h.len() && g.len() == e.len() && g.len() == n.len() && g.len() == z.len())?;
    let which: Vec<_> = (0..g.len()).filter(|&i| ids.contains(&g[i])).collect();
    if which.is_empty() {
        return Ok(None);
    }
    let d = params[0];
    let probes = Probe::build(which.iter().copied(), |i| {
        [
            [e[i] + d, n[i]],
            [e[i] - d, n[i]],
            [e[i], n[i] + d],
            [e[i], n[i] - d],
        ]
    });
    let sample = ground(py, cb, probes)?;
    Ok(Some(
        geometry::sink(z.to_vec(), h, &which, sample.as_slice()?, params).into_pyarray(py),
    ))
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn veg_cliffs<'py>(
    py: Python<'py>,
    index: Input<'py, i64>,
    height: Input<'py, f64>,
    yaw: Input<'py, f64>,
    jitter: Input<'py, f64>,
    e: Input<'py, f64>,
    n: Input<'py, f64>,
    shapes: [f64; 10],
    probe: f64,
    config: [f64; 4],
    cb: &Bound<'py, PyAny>,
) -> PyResult<(Array<'py, f64>, Array<'py, f32>)> {
    let (h, y, j, e, n) = (
        height.as_slice()?,
        yaw.as_slice()?,
        jitter.as_slice()?,
        e.as_slice()?,
        n.as_slice()?,
    );
    let which: Vec<_> = index.as_slice()?.iter().map(|&v| v as usize).collect();
    let m = which.len();
    check(
        h.len() == m
            && y.len() == m
            && j.len() == m
            && n.len() == e.len()
            && which.iter().all(|&i| i < e.len())
            && config[3] >= 1.,
    )?;
    let probes = Probe::build(0..m, |i| {
        geometry::cliff_probes(
            e[which[i]],
            n[which[i]],
            y[i],
            h[i],
            &shapes,
            config[0],
            probe,
        )
    });
    let sample = ground(py, cb, probes)?;
    let z = sample.as_slice()?;
    let mut heights = Vec::with_capacity(m);
    let mut pivots = Vec::with_capacity(m);
    for i in 0..m {
        let (pivot, height) =
            geometry::cliff_fit(h[i], [z[i], z[m + i], z[2 * m + i]], j[i], &shapes, config);
        pivots.push(pivot);
        heights.push(height as f32);
    }
    Ok((pivots.into_pyarray(py), heights.into_pyarray(py)))
}

#[pyfunction]
fn veg_nz_used(groups: Input<'_, i64>, ids: Vec<u8>) -> PyResult<Vec<i64>> {
    Ok(core::used(groups.as_slice()?, &ids)
        .into_iter()
        .map(i64::from)
        .collect())
}

#[pyfunction]
fn veg_tile_groups(groups: Vec<String>, ids: Vec<u8>, used: Vec<i64>) -> Vec<String> {
    core::names(groups, &ids, &used)
}
