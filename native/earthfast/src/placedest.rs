//! Dispatch map picks and hover requests. The default preloader owns its
//! queue. The legacy worker (preload_place_dev) stays Python: it downloads.
mod core;
use pyo3::{
    exceptions::{PyKeyError, PyTypeError, PyValueError},
    prelude::*,
    types::PyFloat,
};

#[pyfunction]
fn place_request(
    msg: &Bound<'_, PyAny>,
    enabled: bool,
    direct: bool,
) -> PyResult<Option<(f64, f64, &'static str)>> {
    let py = msg.py();
    let number = |key: &str| -> PyResult<f64> {
        let value = msg.get_item(key)?;
        if value.is_exact_instance_of::<PyFloat>() {
            return value.extract();
        }
        py.get_type::<PyFloat>().call1((value,))?.extract()
    };
    let point = match number("lat").and_then(|x| number("lon").map(|y| core::point(x, y))) {
        Ok(p) => p,
        Err(e)
            if e.is_instance_of::<PyKeyError>(py)
                || e.is_instance_of::<PyTypeError>(py)
                || e.is_instance_of::<PyValueError>(py) =>
        {
            None
        }
        Err(e) => return Err(e),
    };
    let Some((lat, lon)) = point else {
        return Ok(None);
    };
    let hover = !direct
        && msg
            .call_method1("get", ("hover",))?
            .is(&true.into_pyobject(py)?);
    Ok(if hover && !enabled {
        None
    } else {
        Some((lat, lon, if hover { "hover" } else { "pick" }))
    })
}

/// Resolve the expensive projection once per distinct cell. Sharing a
/// cell between layers does not change the order of the requests.
#[pyfunction]
fn place_layers<'py>(
    cells: &Bound<'py, PyAny>,
    frame: &Bound<'py, PyAny>,
    tiles: Vec<(i64, i64)>,
    town_tiles: Vec<(i64, i64)>,
    grade: bool,
    key: &Bound<'py, PyAny>,
    distance: &Bound<'py, PyAny>,
    coast: bool,
) -> PyResult<(Vec<(Bound<'py, PyAny>, &'static str)>, Vec<(i64, i64)>)> {
    use std::collections::BTreeSet;
    let mut cover = core::Coverage::default();
    let mut town: BTreeSet<_> = town_tiles.into_iter().collect();
    for (x, y) in tiles {
        let keys = cells.call1((frame, x, y))?.extract::<Vec<core::Cell>>()?;
        cover.include(&keys, grade).map_err(PyValueError::new_err)?;
        if town.remove(&(x, y)) {
            cover.towns.extend(keys)
        }
    }
    for (x, y) in town {
        cover
            .towns
            .extend(cells.call1((frame, x, y))?.extract::<Vec<core::Cell>>()?);
    }
    let mut order = Vec::new();
    let mut shore = Vec::new();
    for &cell in cover.roads.union(&cover.towns) {
        let k = key.call1(cell)?;
        let d = distance.call1((&k,))?.extract::<f64>()?;
        // Coast requests use numeric column/row ties, unlike map labels.
        if coast && cover.infrastructure.contains(&cell) {
            shore.push((d, (cell.1, cell.2)));
        }
        let label = format!("{}/{}/{}", cell.0, cell.1, cell.2);
        for (priority, layer, keys) in [
            (0, "roads", &cover.roads),
            (1, "infrastructure", &cover.infrastructure),
            (1, "town_areas", &cover.towns),
        ] {
            if keys.contains(&cell) {
                order.push((priority, d, label.clone(), layer, k.clone()));
            }
        }
    }
    order.sort_by(|a, b| {
        a.0.cmp(&b.0)
            .then_with(|| a.1.partial_cmp(&b.1).unwrap_or(std::cmp::Ordering::Equal))
            .then_with(|| a.2.cmp(&b.2))
            .then_with(|| a.3.cmp(b.3))
    });
    shore.sort_by(|a, b| a.0.total_cmp(&b.0).then_with(|| a.1.cmp(&b.1)));
    Ok((
        order
            .into_iter()
            .map(|(_, _, _, layer, key)| (key, layer))
            .collect(),
        shore.into_iter().map(|(_, xy)| xy).collect(),
    ))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("PLACE_REQUEST_ABI", 2)?;
    m.add_function(wrap_pyfunction!(place_layers, m)?)?;
    m.add_function(wrap_pyfunction!(place_request, m)?)?;
    Ok(())
}
