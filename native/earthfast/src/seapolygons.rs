//! BeamNG water polygon and lake elevation adapters.
mod core;

use self::core::{Area, Rows, Rules};
use crate::dm::Dm;
use numpy::{
    IntoPyArray, PyArray1, PyReadonlyArray1, PyReadonlyArray2, PyReadwriteArray2,
    PyUntypedArrayMethods,
};
use pyo3::{
    exceptions::{PyOverflowError, PyValueError},
    prelude::*,
    types::PyString,
};
use std::f64::consts::PI;

type Vector<'py, T> = Bound<'py, PyArray1<T>>;
type Mask<'py> = PyReadonlyArray2<'py, bool>;
type Column<'py> = Vec<Bound<'py, PyAny>>;
type Columns<'py> = (
    Column<'py>,
    Option<Column<'py>>,
    Option<Column<'py>>,
    Option<Column<'py>>,
);
type Groups<'py> = (Vector<'py, i64>, Vector<'py, i64>, Vector<'py, i64>);
type Choices = (Vec<String>, Vec<String>);

fn invalid() -> PyErr {
    PyValueError::new_err("invalid water polygon array or configuration")
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn sea_feature_rows<'py>(
    py: Python<'py>,
    kind: PyReadonlyArray1<'py, u8>,
    columns: Columns<'py>,
    sea: Choices,
    lakes: Choices,
    rivers: Choices,
    inland: bool,
    intermittent: Option<PyReadonlyArray1<'py, bool>>,
) -> PyResult<Groups<'py>> {
    let (sub, classes, tags, names) = columns;
    let n = sub.len();
    if n != kind.len()
        || [&classes, &tags, &names]
            .iter()
            .any(|c| c.as_ref().is_some_and(|v| v.len() != n))
        || intermittent.as_ref().is_some_and(|v| v.len() != n)
    {
        return Err(invalid());
    }
    let inter = intermittent.as_ref().map(|a| a.as_array());
    let rules = Rules {
        sea: sea.0,
        tags: sea.1,
        lakes: lakes.0,
        lake_skip: lakes.1,
        rivers: rivers.0,
        river_skip: rivers.1,
    };
    let mut rows = Rows::default();
    for (i, &k) in kind.as_array().iter().enumerate() {
        if k != 3 {
            continue;
        }
        let text = |item: &Bound<'py, PyAny>| -> PyResult<String> {
            match item.cast::<PyString>() {
                Ok(s) => Ok(s.to_string_lossy().into_owned()),
                Err(_) => Ok(String::new()),
            }
        };
        let label = |column: &Option<Column<'py>>| -> PyResult<String> {
            match column {
                Some(v) => Ok(v[i].str()?.to_string_lossy().into_owned()),
                None => Ok(String::new()),
            }
        };
        let subtype = text(&sub[i])?;
        let class = classes
            .as_ref()
            .map(|v| text(&v[i]))
            .transpose()?
            .unwrap_or_default();
        rules.classify(
            &mut rows,
            i as i64,
            &subtype,
            &class,
            &label(&tags)?,
            &label(&names)?,
            inland && !inter.as_ref().is_some_and(|a| a[i]),
        );
    }
    Ok((
        rows.sea.into_pyarray(py),
        rows.rivers.into_pyarray(py),
        rows.lakes.into_pyarray(py),
    ))
}

#[pyfunction]
fn sea_polygon(
    py: Python<'_>,
    mut water: PyReadwriteArray2<'_, bool>,
    rings: Vec<PyReadonlyArray2<'_, f64>>,
    transform: (f64, f64, f64, f64),
) -> PyResult<()> {
    let (ox, oy, world, max_lat) = transform;
    if !water.is_c_contiguous()
        || !(0.0..90.).contains(&max_lat)
        || rings
            .iter()
            .any(|a| a.shape()[1] != 2 || !a.is_c_contiguous())
    {
        return Err(invalid());
    }
    let width = water.shape()[1];
    let mask = water.as_slice_mut()?;
    let coords: Vec<_> = rings
        .iter()
        .map(|a| a.as_slice())
        .collect::<Result<_, _>>()?;
    let ok = py.detach(|| {
        let mut projected = Vec::with_capacity(coords.len());
        for ring in coords {
            let mut vertices = Vec::with_capacity(ring.len() / 2);
            for ll in ring.chunks_exact(2) {
                let x = (ll[0] + 180.) / 360. * world;
                let s = ll[1].clamp(-max_lat, max_lat).to_radians().dsin();
                let y = (0.5 - ((1. + s) / (1. - s)).dln() / (4. * PI)) * world;
                if !x.is_finite() || !y.is_finite() {
                    return false;
                }
                vertices.push((x - ox, y - oy));
            }
            projected.push(vertices);
        }
        if projected.iter().all(Vec::is_empty) {
            return false;
        }
        core::rasterise(mask, width, &projected);
        true
    });
    if !ok {
        return Err(invalid());
    }
    Ok(())
}

#[pyfunction]
fn sea_sample_points<'py>(
    py: Python<'py>,
    mask: Mask<'py>,
    mode: &str,
    config: (usize, usize, usize, usize),
    transform: (f64, f64, f64),
    wet: Option<Mask<'py>>,
) -> PyResult<(Vector<'py, f64>, Vector<'py, f64>)> {
    let (limit, minimum, inner, outer) = config;
    if !mask.is_c_contiguous()
        || wet
            .as_ref()
            .is_some_and(|w| w.shape() != mask.shape() || !w.is_c_contiguous())
    {
        return Err(invalid());
    }
    let area = match mode {
        "sea" => Area::Tagged,
        "lake" => Area::Lake { minimum },
        "shore" if inner > 0 && inner <= outer && outer <= i16::MAX as usize => {
            Area::Shore { inner, outer }
        }
        _ => return Err(invalid()),
    };
    let (ox, oy, world) = transform;
    let width = mask.shape()[1];
    let pixels = mask.as_slice()?;
    let wet = wet.as_ref().map(|a| a.as_slice()).transpose()?;
    let (lat, lon): (Vec<_>, Vec<_>) = py.detach(|| {
        core::sample_pixels(pixels, width, wet, area, limit)
            .into_iter()
            .map(|(x, y)| {
                let mx = ox + x as f64 + 0.5;
                let my = oy + y as f64 + 0.5;
                let lat = (PI * (1. - 2. * my / world)).dsinh().datan().to_degrees();
                (lat, mx / world * 360. - 180.)
            })
            .unzip()
    });
    Ok((lat.into_pyarray(py), lon.into_pyarray(py)))
}

#[pyfunction]
fn sea_near_level(e: PyReadonlyArray1<'_, f64>, maximum: f64) -> bool {
    core::tagged(e.as_array().to_vec(), maximum)
}

#[pyfunction]
fn sea_shore_ground(e: PyReadonlyArray1<'_, f64>, pct: f64) -> PyResult<Option<f64>> {
    if !(0.0..=100.).contains(&pct) {
        return Err(invalid());
    }
    Ok(core::shore(e.as_array().to_vec(), pct))
}

#[pyfunction]
fn sea_lake_surface(e: PyReadonlyArray1<'_, f64>, flat: f64) -> Option<f64> {
    core::lake(e.as_array().to_vec(), flat)
}

#[pyfunction]
fn sea_lake_height(surface: f64, drop: f64, q: f64, shore: Option<f64>) -> PyResult<f64> {
    let z = core::lake_level(surface, shore, drop, q);
    if z.is_nan() {
        return Err(PyValueError::new_err("cannot convert float NaN to integer"));
    }
    if z.is_infinite() {
        return Err(PyOverflowError::new_err(
            "cannot convert float infinity to integer",
        ));
    }
    Ok(z)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("SEA_POLYGONS_ABI", 1)?;
    m.add_function(wrap_pyfunction!(sea_feature_rows, m)?)?;
    m.add_function(wrap_pyfunction!(sea_polygon, m)?)?;
    m.add_function(wrap_pyfunction!(sea_sample_points, m)?)?;
    m.add_function(wrap_pyfunction!(sea_near_level, m)?)?;
    m.add_function(wrap_pyfunction!(sea_shore_ground, m)?)?;
    m.add_function(wrap_pyfunction!(sea_lake_surface, m)?)?;
    m.add_function(wrap_pyfunction!(sea_lake_height, m)?)?;
    Ok(())
}
