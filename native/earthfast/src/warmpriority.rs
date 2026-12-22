//! Reuse the game's ENU transforms in a single call instead of allocating
//! NumPy arrays for every cell. The bounding box adapter keeps the exact
//! budget exception, wrap handling and clip rules of mapcells.cells_for_bbox.
mod core;
use super::{e2g_one, frame_of, g2e_one};
use core::Key;
use numpy::{PyReadonlyArray1, PyReadonlyArray2};
use pyo3::{prelude::*, types::PyList};

fn promote<'py>(
    keys: &Bound<'py, PyList>,
    own: usize,
    first: Vec<Key>,
) -> PyResult<Bound<'py, PyList>> {
    if first.is_empty() {
        return Ok(keys.clone());
    }
    let raw = keys.extract::<Vec<Key>>()?;
    let Some(indices) = core::promote(&raw, own, &first) else {
        return Ok(keys.clone());
    };
    let out = PyList::empty(keys.py());
    for i in indices {
        out.append(keys.get_item(i)?)?
    }
    Ok(out)
}

#[pyfunction]
fn warm_first<'py>(
    keys: &Bound<'py, PyList>,
    own: usize,
    first: Vec<Key>,
) -> PyResult<Bound<'py, PyList>> {
    promote(keys, own, first)
}

fn distance(
    o: &[f64; 3],
    r: &[[f64; 3]; 3],
    (z, ix, iy): Key,
    motion: (f64, f64, f64, f64),
    speed: f64,
    penalty: f64,
    hypot: &Bound<'_, PyAny>,
) -> PyResult<f64> {
    let (x, y, vx, vy) = motion;
    if !(0..=30).contains(&z) {
        return Err(pyo3::exceptions::PyValueError::new_err("invalid map zoom"));
    }
    let n = (1u64 << z) as f64;
    let lat = libm::atan(libm::sinh(
        std::f64::consts::PI * (1.0 - 2.0 * (iy as f64 + 0.5) / n),
    ))
    .to_degrees();
    let lon = (ix as f64 + 0.5) / n * 360. - 180.;
    let (cx, cy, _) = g2e_one(lat, lon, 0., o, r);
    let (dx, dy) = (cx - x, cy - y);
    let distance: f64 = hypot.call1((dx, dy))?.extract()?;
    Ok(if speed > 1.0 && dx * vx + dy * vy < 0. {
        distance * penalty
    } else {
        distance
    })
}

#[pyfunction]
fn warm_cell_key(
    origin: PyReadonlyArray1<'_, f64>,
    rotation: PyReadonlyArray2<'_, f64>,
    key: Key,
    motion: (f64, f64, f64, f64),
    penalty: f64,
    hypot: &Bound<'_, PyAny>,
) -> PyResult<f64> {
    let (o, r) = frame_of(&origin, &rotation)?;
    let speed = hypot.call1((motion.2, motion.3))?.extract()?;
    distance(&o, &r, key, motion, speed, penalty, hypot)
}

#[pyfunction]
fn warm_plan<'py>(
    py: Python<'py>,
    origin: PyReadonlyArray1<'py, f64>,
    rotation: PyReadonlyArray2<'py, f64>,
    motion: (f64, f64, f64, f64),
    settings: (f64, f64, f64),
    seconds: Vec<f64>,
    minimum: Vec<f64>,
    tree: &Bound<'py, PyAny>,
    first: &Bound<'py, PyAny>,
    bbox: &Bound<'py, PyAny>,
    hypot: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyList>> {
    let (o, r) = frame_of(&origin, &rotation)?;
    let (x, y, vx, vy) = motion;
    let (reach, around, penalty) = settings;
    let speed: f64 = hypot.call1((vx, vy))?.extract()?;
    let steps = core::steps(speed, &seconds, &minimum);
    let points: Vec<(f64, f64)> = if tree.is_none() {
        steps
            .into_iter()
            .map(|t| (x + vx * t, y + vy * t))
            .collect()
    } else {
        tree.call_method1("points_at", (steps,))?.extract()?
    };
    let mut objects = std::collections::HashMap::new();
    let (keys, own) = core::gather(
        &points,
        (x, y),
        reach,
        around,
        |px, py, radius| -> PyResult<_> {
            let (lat, lon, _) = e2g_one(px, py, 0., &o, &r);
            let dlat = radius / 111320.0;
            let dlon = radius / (111320.0 * libm::cos(lat.to_radians()).max(0.05));
            let mut cells = Vec::new();
            for item in bbox
                .call1((lat - dlat, lon - dlon, lat + dlat, lon + dlon))?
                .try_iter()?
            {
                let item = item?;
                let key = item.extract::<Key>()?;
                objects.entry(key).or_insert(item);
                cells.push(key);
            }
            Ok(cells)
        },
        |key| distance(&o, &r, key, motion, speed, penalty, hypot),
    )?;
    let out = PyList::new(py, keys.iter().map(|k| &objects[k]))?;
    if first.is_truthy()? {
        promote(&out, own, first.extract()?)
    } else {
        Ok(out)
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("WARM_PRIORITY_ABI", 1)?;
    m.add_function(wrap_pyfunction!(warm_cell_key, m)?)?;
    m.add_function(wrap_pyfunction!(warm_first, m)?)?;
    m.add_function(wrap_pyfunction!(warm_plan, m)?)?;
    Ok(())
}
