//! Inspect live Python material tables once per hello. No cache: the server
//! can change the enabled road surfaces and material tables before writing.
mod core;
use self::core::{Formats, Materials, EXTENDED, PLAIN};
use numpy::{ndarray::Array2, Element, IntoPyArray, PyArray1, PyArray2};
use pyo3::exceptions::{PyMemoryError, PyRecursionError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFrozenSet, PyList, PySet, PyString, PyTuple};

type Module<'py> = Bound<'py, PyModule>;
type Value<'py> = Bound<'py, PyAny>;

// {"m": name} marks are nested only in dict values, lists, and tuples.
// Plain bne_ names on rail/road tables also occur in keys and sets.
fn visit(
    value: &Value<'_>,
    formats: Formats,
    named: bool,
    out: &mut Materials,
    depth: usize,
) -> PyResult<()> {
    if depth > 256 {
        return Err(PyRecursionError::new_err(
            "prewarm: recursive material table",
        ));
    }
    if value.is_instance_of::<PyString>() {
        if named {
            out.named(value.extract()?);
        }
    } else if let Ok(d) = value.cast::<PyDict>() {
        for (key, child) in d.iter() {
            if named {
                visit(&key, Formats::default(), true, out, depth + 1)?;
            }
            if child.is_instance_of::<PyString>()
                && key.is_instance_of::<PyString>()
                && key.extract::<&str>()? == "m"
            {
                out.add(child.extract()?, formats);
            }
            visit(&child, formats, named, out, depth + 1)?;
        }
    } else if let Ok(items) = value.cast::<PyTuple>() {
        for item in items.iter() {
            visit(&item, formats, named, out, depth + 1)?;
        }
    } else if let Ok(items) = value.cast::<PyList>() {
        for item in items.iter() {
            visit(&item, formats, named, out, depth + 1)?;
        }
    } else if named && (value.is_instance_of::<PySet>() || value.is_instance_of::<PyFrozenSet>()) {
        for item in value.try_iter()? {
            visit(&item?, Formats::default(), true, out, depth + 1)?;
        }
    }
    Ok(())
}

fn scan(module: &Module<'_>, formats: Formats, names: bool, out: &mut Materials) -> PyResult<()> {
    for (key, value) in module.dict().iter() {
        let name = key.extract::<&str>()?;
        let upper = if name.is_ascii() {
            name.bytes().any(|b| b.is_ascii_uppercase())
                && !name.bytes().any(|b| b.is_ascii_lowercase())
        } else {
            key.call_method0("isupper")?.is_truthy()?
        };
        if upper {
            // The V2 draw-order prefixes are not material names.
            visit(
                &value,
                formats,
                names && !name.starts_with("V2_ORDER_"),
                out,
                0,
            )?;
        }
    }
    Ok(())
}

fn include(out: &mut Materials, values: &Value<'_>, formats: Formats) -> PyResult<()> {
    for item in values.try_iter()? {
        out.add(item?.extract()?, formats);
    }
    Ok(())
}

type Plain<'py> = (Vec<Value<'py>>, Module<'py>, Module<'py>);

#[pyfunction]
fn prewarm_materials(
    common: Vec<Module<'_>>,
    roadmesh: Module<'_>,
    shared: Vec<Value<'_>>,
    extra: Vec<String>,
    plain: Option<Plain<'_>>,
    plazas: Option<Module<'_>>,
) -> PyResult<(Vec<String>, Vec<String>)> {
    let formats = Formats {
        plain: plain.is_some(),
        extended: plazas.is_some(),
    };
    let mut out = Materials::default();
    for (i, name) in extra.iter().enumerate() {
        // Only line yellow and white also use the extended vertex format.
        out.add(
            name,
            Formats {
                extended: formats.extended && i < 2,
                ..formats
            },
        );
    }
    for entries in shared {
        include(&mut out, &entries, formats)?;
    }
    for module in common {
        scan(&module, formats, false, &mut out)?;
    }
    scan(&roadmesh, formats, formats.plain, &mut out)?;
    if let Some((tables, rails, railways)) = plain {
        for table in tables {
            include(&mut out, &table, PLAIN)?;
        }
        for key in core::ROAD_NAMES {
            out.add(roadmesh.getattr(key)?.extract()?, PLAIN);
        }
        scan(&rails, PLAIN, true, &mut out)?;
        scan(&railways, PLAIN, true, &mut out)?;
    }
    if let Some(module) = plazas {
        scan(&module, EXTENDED, false, &mut out)?;
    }
    Ok(out.lists())
}

fn array<T: Element, const N: usize>(
    py: Python<'_>,
    values: Vec<[T; N]>,
) -> Bound<'_, PyArray2<T>> {
    Array2::from_shape_vec((values.len(), N), values.into_flattened())
        .unwrap()
        .into_pyarray(py)
}

type Geometry<'py> = (
    Bound<'py, PyArray2<f64>>,
    Bound<'py, PyArray2<i64>>,
    Bound<'py, PyArray2<f64>>,
    Bound<'py, PyArray1<i64>>,
    Option<Bound<'py, PyArray2<f64>>>,
    Option<Bound<'py, PyArray2<u8>>>,
);

#[pyfunction]
fn prewarm_geometry(py: Python<'_>, count: usize, extended: bool) -> PyResult<Geometry<'_>> {
    let mesh = core::mesh(count, extended)
        .ok_or_else(|| PyMemoryError::new_err("prewarm: too many materials"))?;
    Ok((
        array(py, mesh.positions),
        array(py, mesh.triangles),
        array(py, mesh.uv),
        mesh.materials.into_pyarray(py),
        mesh.uv2.map(|v| array(py, v)),
        mesh.colors.map(|v| array(py, v)),
    ))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("PREWARM_ABI", 1)?;
    m.add_function(wrap_pyfunction!(prewarm_materials, m)?)?;
    m.add_function(wrap_pyfunction!(prewarm_geometry, m)?)?;
    Ok(())
}
