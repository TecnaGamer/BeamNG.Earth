//! Temporary interface to the server's raw messages and published tables.
use super::*;
use pyo3::{
    exceptions::{PyIndexError, PyValueError},
    prelude::*,
    types::{PyDict, PyInt, PyTuple},
    IntoPyObjectExt,
};

fn integer(v: &Bound<'_, PyAny>) -> PyResult<i64> {
    if v.is_exact_instance_of::<PyInt>() {
        return v.extract();
    }
    v.py().get_type::<PyInt>().call1((v,))?.extract()
}

fn read_bands(raw: &Bound<'_, PyDict>) -> PyResult<[Band; 8]> {
    let bad = || PyValueError::new_err("snow bands: 8 rows of 5 [z, pole, equator, forest, age h]");
    let mut bands = [[0; 5]; 8];
    let mut n = 0;
    for row in raw.as_any().get_item("bands")?.try_iter()? {
        let dst = bands.get_mut(n).ok_or_else(bad)?;
        let row = row?;
        let mut values = row.try_iter()?;
        for x in dst {
            *x = values.next().ok_or_else(bad)??.extract()?;
        }
        if values.next().transpose()?.is_some() {
            return Err(bad());
        }
        n += 1;
    }
    if n != 8 {
        return Err(bad());
    }
    Ok(bands)
}

fn read_shares(raw: &Bound<'_, PyDict>) -> PyResult<Vec<i64>> {
    let conditions = raw.as_any().get_item("conds")?.extract::<Vec<u8>>()?;
    let mut zones = None;
    if let Some(look) = raw.get_item("look")? {
        if look.is_truthy()? {
            let values = look.get_item("shares")?;
            let mut out = [[0; 3]; 5];
            for z in 0..3 {
                for (c, row) in out.iter_mut().enumerate() {
                    row[z] = integer(&values.get_item(c)?.get_item(z)?)?;
                }
            }
            zones = Some(out);
        }
    }
    Ok(shares(&conditions, zones))
}

fn relief(raw: &Bound<'_, PyDict>) -> PyResult<Option<i64>> {
    raw.get_item("relief")?
        .filter(|v| !v.is_none())
        .as_ref()
        .map(integer)
        .transpose()
}

#[pyfunction]
fn snow_w2_table<'py>(
    py: Python<'py>,
    raw: &Bound<'py, PyDict>,
    prev: &Bound<'py, PyAny>,
) -> PyResult<(Bound<'py, PyTuple>, Bound<'py, PyTuple>, Vec<i64>)> {
    let bands = read_bands(raw)?;
    let top = relief(raw)?;
    let bins = prev
        .try_iter()?
        .map(|x| x?.extract::<i64>())
        .collect::<PyResult<Vec<_>>>()?;
    let road = read_shares(raw)?;
    let (table, next) = rows(&bands, &bins, top);
    let tuples = table.into_iter().map(|[z, c, d, a]| (z, c, d, a));
    Ok((
        PyTuple::new(py, tuples)?,
        PyTuple::new(py, road)?,
        next.to_vec(),
    ))
}

fn invalid_slots(n: usize) -> PyErr {
    PyValueError::new_err(format!("snow table road shares: 5 or 15, got {n}"))
}

#[pyfunction]
fn snow_road_shares<'py>(
    py: Python<'py>,
    raw: &Bound<'py, PyDict>,
) -> PyResult<Bound<'py, PyTuple>> {
    // Preserve validation without computing discarded terrain rows and bins.
    read_bands(raw)?;
    relief(raw)?;
    PyTuple::new(py, slots(read_shares(raw)?).map_err(invalid_slots)?)
}

#[pyfunction]
fn snow_road_slots(road: &Bound<'_, PyAny>) -> PyResult<Vec<i64>> {
    let mut values = Vec::with_capacity(15);
    for v in road.try_iter()? {
        let v = v?;
        let n = if v.is_exact_instance_of::<PyInt>() {
            v
        } else {
            road.py().get_type::<PyInt>().call1((v,))?
        };
        // Preserve the sign of Python integers outside the native range.
        values.push(match n.extract::<i64>() {
            Ok(x) => x,
            Err(e) if e.is_instance_of::<pyo3::exceptions::PyOverflowError>(road.py()) => {
                if n.lt(0)? {
                    i64::MIN
                } else {
                    i64::MAX
                }
            }
            Err(e) => return Err(e),
        });
    }
    slots(values).map_err(invalid_slots)
}

#[pyfunction]
fn snow_update_roads<'py>(
    py: Python<'py>,
    old: &Bound<'py, PyAny>,
    pending: &Bound<'py, PyAny>,
    look: &Bound<'py, PyAny>,
    raw: &Bound<'py, PyAny>,
    hour: &Bound<'py, PyAny>,
    table: bool,
) -> PyResult<Bound<'py, PyAny>> {
    let mut road = old.clone();
    if table && !old.is_none() {
        road = old.getattr("road")?;
        if road.len()? != raw.len()? || old.getattr("rows")?.ne(look)? {
            road = py.None().into_bound(py);
        }
    }
    // A repeated hour keeps both Python objects, without copying 45 values.
    if !road.is_none() && !pending.is_none() && pending.get_item(1)?.eq(hour)? {
        return (road, pending).into_bound_py_any(py);
    }
    let prev = road.extract::<Option<Vec<i64>>>()?;
    let wait = if prev.is_some() {
        pending.extract::<Option<(Vec<Option<i64>>, f64)>>()?
    } else {
        None
    };
    let prior = wait.as_ref().map(|(v, t)| (v.as_slice(), *t));
    let result = update(
        prev.as_deref(),
        prior,
        &raw.extract::<Vec<i64>>()?,
        hour.extract()?,
    )
    .map_err(|_| PyIndexError::new_err("tuple index out of range"))?;
    match result {
        Update::Repeat => (road, pending).into_bound_py_any(py),
        Update::Clear => (road, py.None()).into_bound_py_any(py),
        Update::Wait(levels) => (road, (PyTuple::new(py, levels)?, hour)).into_bound_py_any(py),
        Update::Draw(new) => (PyTuple::new(py, new)?, py.None()).into_bound_py_any(py),
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("SNOW_TABLE_ABI", 1)?;
    m.add("ROAD_LEVELS", PyTuple::new(m.py(), LEVELS)?)?;
    m.add("ROAD_SNAP", PyTuple::new(m.py(), SNAP)?)?;
    m.add("ROAD_STEP", STEP)?;
    m.add_function(wrap_pyfunction!(snow_w2_table, m)?)?;
    m.add_function(wrap_pyfunction!(snow_road_slots, m)?)?;
    m.add_function(wrap_pyfunction!(snow_road_shares, m)?)?;
    m.add_function(wrap_pyfunction!(snow_update_roads, m)?)?;
    Ok(())
}
