mod core;
use numpy::{
    ndarray::Array2, IntoPyArray, PyArray1, PyArray2, PyReadonlyArray1, PyReadonlyArray2,
    PyUntypedArrayMethods,
};
use pyo3::{
    exceptions::{PyIndexError, PyValueError},
    prelude::*,
};

#[pyfunction]
fn cdae_group<'py>(
    py: Python<'py>,
    t: PyReadonlyArray2<'py, i64>,
    ids: PyReadonlyArray1<'py, i64>,
    nmat: usize,
) -> PyResult<(Bound<'py, PyArray2<i64>>, Bound<'py, PyArray1<i64>>)> {
    if t.shape()[1] != 3 || !t.is_c_contiguous() {
        return Err(PyValueError::new_err("expected contiguous triangles"));
    }
    let tris = t.as_slice()?;
    let keys = ids.as_slice()?;
    let result = py
        .detach(|| core::group(tris, keys, nmat))
        .map_err(PyValueError::new_err)?;
    let triangles = Array2::from_shape_vec((keys.len(), 3), result.tris).unwrap();
    Ok((triangles.into_pyarray(py), result.ids.into_pyarray(py)))
}

use pyo3::types::{PyDict, PyList};
type Obj<'py> = Bound<'py, PyAny>;
type Layer<'py> = Bound<'py, PyDict>;
type Lod<'py> = (Obj<'py>, Layer<'py>);
type Collider<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Mapping<'py> = (
    Bound<'py, PyList>,
    Obj<'py>,
    Vec<Lod<'py>>,
    Vec<Collider<'py>>,
    Vec<Layer<'py>>,
);

/// Collect every channel before pruning. Rebuild only changed dictionaries
/// so a part reused by a later write always retains its original indices.
#[pyfunction]
fn cdae_prune<'py>(
    py: Python<'py>,
    materials: &Bound<'py, PyList>,
    primary: &Obj<'py>,
    mut lods: Vec<Lod<'py>>,
    mut collisions: Vec<Collider<'py>>,
    mut parts: Vec<Layer<'py>>,
    cast: &Obj<'py>,
) -> PyResult<Option<Mapping<'py>>> {
    let count = materials.len();
    let mut channels = Vec::with_capacity(1 + lods.len() + collisions.len() + parts.len());
    let mut push = |item: Option<Obj<'py>>| -> PyResult<()> {
        channels.push(match item {
            Some(a) if !a.is_none() => {
                Some(cast.call1((a,))?.extract::<PyReadonlyArray1<'py, i64>>()?)
            }
            _ => None,
        });
        Ok(())
    };
    push(Some(primary.clone()))?;
    for (_, d) in &lods {
        push(d.get_item("tri_materials")?)?;
    }
    for (_, _, ids) in &collisions {
        push(Some(ids.clone()))?;
    }
    for d in &parts {
        push(d.get_item("tri_materials")?)?;
    }
    let views = channels
        .iter()
        .map(|v| v.as_ref().map(|v| v.as_slice()).transpose())
        .collect::<Result<Vec<_>, _>>()?;
    let Some(result) = py.detach(|| core::prune(count, &views)).map_err(|(k, n)| {
        PyIndexError::new_err(format!(
            "index {k} is out of bounds for axis 0 with size {n}"
        ))
    })?
    else {
        return Ok(None);
    };
    let selected = PyList::empty(py);
    for i in result.used {
        selected.append(materials.get_item(i)?)?;
    }
    let mut ids = result.channels.into_iter();
    let primary = ids
        .next()
        .flatten()
        .ok_or_else(|| PyValueError::new_err("missing material channel"))?
        .into_pyarray(py);
    let update = |d: &mut Layer<'py>, ids: Option<Vec<i64>>| -> PyResult<()> {
        if let Some(v) = ids {
            *d = d.copy()?;
            d.set_item("tri_materials", v.into_pyarray(py))?;
        }
        Ok(())
    };
    for (_, d) in &mut lods {
        update(d, ids.next().flatten())?;
    }
    for (_, _, channel) in &mut collisions {
        if let Some(v) = ids.next().flatten() {
            *channel = v.into_pyarray(py).into_any();
        }
    }
    for d in &mut parts {
        update(d, ids.next().flatten())?;
    }
    Ok(Some((
        selected,
        primary.into_any(),
        lods,
        collisions,
        parts,
    )))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("CDAE_MATERIALS_ABI", 1)?;
    m.add_function(wrap_pyfunction!(cdae_group, m)?)?;
    m.add_function(wrap_pyfunction!(cdae_prune, m)?)
}
