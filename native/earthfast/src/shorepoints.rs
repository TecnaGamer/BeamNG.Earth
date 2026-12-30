//! NumPy bridge for beaches.sand_points. Sample callbacks receive original
//! point indices and NumPy float64 offsets, including the signs of zero.
mod core;

use crate::dm::Dm;
use numpy::{IntoPyArray, PyArray1, PyReadonlyArray1};
use pyo3::{
    basic::CompareOp,
    exceptions::{PyIndexError, PyValueError},
    prelude::*,
};

fn matching(values: &Bound<PyAny>, target: u8, out: &mut Vec<bool>) -> PyResult<()> {
    out.clear();
    if let Ok(bytes) = values.extract::<PyReadonlyArray1<u8>>() {
        if let Ok(slice) = bytes.as_slice() {
            out.extend(slice.iter().map(|&v| v == target));
        } else {
            out.extend(bytes.as_array().iter().map(|&v| v == target));
        }
    } else {
        // Preserve equality on non-byte observations rather than narrowing them.
        let mask = values.rich_compare(target, CompareOp::Eq)?;
        let mask = mask.extract::<PyReadonlyArray1<bool>>()?;
        out.extend(mask.as_array().iter().copied());
    }
    Ok(())
}

fn point_classes(values: &Bound<PyAny>, bare: u8, grass: u8) -> PyResult<Vec<u8>> {
    if let Ok(bytes) = values.extract::<PyReadonlyArray1<u8>>() {
        return Ok(match bytes.as_slice() {
            Ok(slice) => slice.to_vec(),
            Err(_) => bytes.as_array().iter().copied().collect(),
        });
    }
    let (mut a, mut b) = (Vec::new(), Vec::new());
    matching(values, bare, &mut a)?;
    matching(values, grass, &mut b)?;
    Ok(a.into_iter()
        .zip(b)
        .map(|(a, b)| {
            if a {
                bare
            } else if b {
                grass
            } else {
                0
            }
        })
        .collect())
}

#[pyfunction]
fn sand_points<'py>(
    py: Python<'py>,
    classes: &Bound<'py, PyAny>,
    sample: &Bound<'py, PyAny>,
    codes: [u8; 3],
    directions: usize,
    steps: Vec<f64>,
    open_water: f64,
    grass_bare: f64,
) -> PyResult<Bound<'py, PyArray1<bool>>> {
    let [bare, grass, water] = codes;
    let policy = core::Policy {
        bare,
        grass,
        water,
        steps: &steps,
        open_water,
        grass_bare,
    };
    let classes = point_classes(classes, bare, grass)?;
    let turn = std::f64::consts::TAU / directions as f64;
    let dirs: Vec<_> = (0..directions)
        .map(|i| {
            let angle = i as f64 * turn;
            (angle.dcos(), angle.dsin())
        })
        .collect();
    let scalar = py.import("numpy")?.getattr("float64")?;
    let flags = core::classify(&classes, policy, &dirs, |q, near, far| {
        let idx = q.indices.to_vec().into_pyarray(py);
        let read = |(dx, dy): (f64, f64), mask: &mut Vec<bool>| {
            let result = sample.call1((&idx, scalar.call1((dx,))?, scalar.call1((dy,))?))?;
            matching(&result, q.target, mask)
        };
        read(q.offsets[0], near)?;
        read(q.offsets[1], far)?;
        let n = q.indices.len();
        if near.len() != n || far.len() != n {
            if near.len() == 1 && far.len() == n {
                near.resize(n, near[0]);
            } else if far.len() == 1 && near.len() == n {
                far.resize(n, far[0]);
            } else if near.len() == far.len() {
                return Err(PyIndexError::new_err(format!(
                    "boolean index did not match indexed array along axis 0; size of axis is {n} but size of corresponding boolean axis is {}", near.len())));
            } else {
                return Err(PyValueError::new_err("shore sample lengths do not match"));
            }
        }
        Ok(())
    })?;
    Ok(flags.into_pyarray(py))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("SHORE_POINTS_ABI", 1)?;
    m.add_function(wrap_pyfunction!(sand_points, m)?)?;
    Ok(())
}
