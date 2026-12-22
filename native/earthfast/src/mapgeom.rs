//! Overture feature and ring adapters. Keep u8 kinds, i64 offsets, and
//! caller-visible geometry nesting exactly as expected by mapgeom.Features.
mod core;
use numpy::{
    ndarray::Array2, Element, IntoPyArray, PyArray1, PyArray2, PyArrayMethods, PyReadonlyArray2,
    PyUntypedArrayMethods,
};
use pyo3::{
    exceptions::{PyIndexError, PyKeyError, PyOverflowError, PyValueError},
    prelude::*,
    types::PyList,
};
use std::borrow::Cow;

type Obj<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("MAP_GEOMETRY_ABI", 1)?;
    m.add_function(wrap_pyfunction!(mapgeom_parse, m)?)?;
    m.add_function(wrap_pyfunction!(mapgeom_build, m)?)?;
    m.add_function(wrap_pyfunction!(mapgeom_clip, m)?)?;
    m.add_function(wrap_pyfunction!(mapgeom_clip_parts, m)?)?;
    m.add_function(wrap_pyfunction!(mapgeom_simplify, m)?)?;
    m.add_function(wrap_pyfunction!(mapgeom_simplify_parts, m)?)?;
    Ok(())
}

fn matrix<T: Element>(py: Python<'_>, data: Vec<T>, dim: usize) -> PyResult<Obj<'_>> {
    let n = data
        .len()
        .checked_div(dim)
        .ok_or_else(|| PyValueError::new_err("empty coordinate dimension"))?;
    Ok(Array2::from_shape_vec((n, dim), data)
        .map_err(|e| PyValueError::new_err(e.to_string()))?
        .into_pyarray(py)
        .into_any())
}

#[pyfunction]
fn mapgeom_parse<'py>(py: Python<'py>, data: &[u8], error: &Obj<'py>) -> PyResult<(u8, List<'py>)> {
    let result = if data.len() >= 16384 {
        py.detach(|| core::parse(data))
    } else {
        core::parse(data)
    };
    use core::WkbError::*;
    let (kind, parts) = match result {
        Ok(g) => g,
        Err(Dimension(n)) => return Err(PyKeyError::new_err(n)),
        Err(Count(off)) => {
            let msg=format!("unpack_from requires a buffer of at least {} bytes for unpacking 4 bytes at offset {off} (actual buffer size is {})",off+4,data.len());
            return Err(PyErr::from_value(
                py.import("struct")?.call_method1("error", (msg,))?,
            ));
        }
        Err(reason) => {
            let msg = if let Unsupported(tag) = reason {
                format!("unsupported WKB type {tag}")
            } else {
                "truncated WKB".to_owned()
            };
            return Err(PyErr::from_value(error.call1((msg,))?));
        }
    };
    let output = PyList::empty(py);
    for part in parts {
        let rings = PyList::empty(py);
        for ring in part {
            rings.append(matrix(py, ring.into_flattened(), 2)?)?;
        }
        output.append(rings)?;
    }
    Ok((kind, output))
}

type Columns<'py> = (
    Bound<'py, PyArray1<u8>>,
    Bound<'py, PyArray1<i64>>,
    Bound<'py, PyArray1<i64>>,
    Bound<'py, PyArray1<i64>>,
    Obj<'py>,
);

#[pyfunction]
fn mapgeom_build<'py>(geoms: &Obj<'py>, np: &Obj<'py>) -> PyResult<Columns<'py>> {
    let py = geoms.py();
    let coords = PyList::empty(py);
    let mut kinds = Vec::new();
    let (mut parts, mut rings, mut offsets) = (vec![0i64], vec![0i64], vec![0i64]);
    let mut n = 0;
    for item in geoms.try_iter()? {
        let g = item?;
        kinds.push(g.get_item(0)?.extract::<u8>()?);
        for part in g.get_item(1)?.try_iter()? {
            for arr in part?.try_iter()? {
                let ring = arr?;
                n += ring.len()? as i64;
                offsets.push(n);
                coords.append(ring)?;
            }
            rings.push(offsets.len() as i64 - 1);
        }
        parts.push(rings.len() as i64 - 1);
    }
    // NumPy's concatenate also handles heterogeneous and strided inputs
    // with its normal dtype promotion before the final float64 conversion.
    let lonlat = if coords.is_empty() {
        matrix::<f64>(py, Vec::new(), 2)?
    } else {
        let combined = np.call_method1("concatenate", (coords,))?;
        np.call_method1("ascontiguousarray", (combined, np.getattr("float64")?))?
    };
    Ok((
        PyArray1::from_vec(py, kinds),
        PyArray1::from_vec(py, parts),
        PyArray1::from_vec(py, rings),
        PyArray1::from_vec(py, offsets),
        lonlat,
    ))
}

fn values<'a, T: Element + Copy>(
    ring: &'a PyReadonlyArray2<'_, T>,
) -> PyResult<(Cow<'a, [T]>, usize)> {
    let dim = ring.shape()[1];
    if dim < 2 {
        return Err(PyIndexError::new_err(
            "expected at least two ring coordinates",
        ));
    }
    let data = if ring.is_c_contiguous() {
        Cow::Borrowed(ring.as_slice()?)
    } else {
        Cow::Owned(ring.as_array().iter().copied().collect())
    };
    Ok((data, dim))
}

fn as_f64<'py>(ring: &Obj<'py>) -> PyResult<Obj<'py>> {
    if ring.is_instance_of::<PyArray2<f64>>() {
        return Ok(ring.clone());
    }
    let np = ring.py().import("numpy")?;
    np.call_method1("asarray", (ring, np.getattr("float64")?))
}

fn area_error(err: core::AreaError) -> PyErr {
    match err {
        core::AreaError::Overflow => PyOverflowError::new_err("intermediate overflow in fsum"),
        core::AreaError::OppositeInfinities => PyValueError::new_err("-inf + inf in fsum"),
    }
}

fn clip<'py>(ring: &Obj<'py>, bounds: [f64; 4], raw: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    let py = ring.py();
    if let Ok(a) = ring.cast::<PyArray2<f32>>() {
        let a = a.try_readonly()?;
        let (points, dim) = values(&a)?;
        let np = py.import("numpy")?;
        let mut wide = [false; 4];
        for (k, w) in wide.iter_mut().enumerate() {
            let ty = np.call_method1("result_type", (ring, raw.get_item(k)?))?;
            *w = ty.getattr("itemsize")?.extract::<usize>()? > 4;
        }
        return match core::clip32(&points, dim, bounds, wide).map_err(area_error)? {
            Some(core::Precision::Single(v)) => Ok(Some(matrix(py, v, dim)?)),
            Some(core::Precision::Double(v)) => Ok(Some(matrix(py, v, dim)?)),
            None => Ok(None),
        };
    }
    let a = as_f64(ring)?.extract::<PyReadonlyArray2<'_, f64>>()?;
    let (points, dim) = values(&a)?;
    let kernel = || core::clip(&points, dim, bounds);
    let result = if points.len() >= 8192 {
        py.detach(kernel)
    } else {
        kernel()
    };
    let Some((data, crossed)) = result.map_err(area_error)? else {
        return Ok(None);
    };
    let out = matrix(py, data, dim)?;
    // Integer rings acquire a floating dtype only on an intersection.
    if !crossed && !ring.is_instance_of::<PyArray2<f64>>() && ring.hasattr("dtype")? {
        return Ok(Some(out.call_method1("astype", (ring.getattr("dtype")?,))?));
    }
    Ok(Some(out))
}

#[pyfunction]
fn mapgeom_clip<'py>(ring: &Obj<'py>, bounds: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    clip(ring, bounds.extract()?, bounds)
}

#[pyfunction]
fn mapgeom_clip_parts<'py>(parts: &Obj<'py>, bounds: &Obj<'py>) -> PyResult<(List<'py>, bool)> {
    let coords = bounds.extract::<[f64; 4]>()?;
    let py = parts.py();
    let output = PyList::empty(py);
    let mut changed = false;
    for part in parts.try_iter()? {
        let rings = part?;
        let ext = rings.get_item(0)?;
        let a = as_f64(&ext)?.extract::<PyReadonlyArray2<'_, f64>>()?;
        let (data, dim) = values(&a)?;
        if data.is_empty() {
            return Err(PyValueError::new_err(
                "zero-size array to reduction operation minimum which has no identity",
            ));
        }
        if core::inside(&data, dim, coords) {
            // Preserve the original part and all its holes by reference.
            output.append(rings)?;
            continue;
        }
        changed = true;
        let Some(exterior) = clip(&ext, coords, bounds)? else {
            continue;
        };
        let kept = PyList::empty(py);
        kept.append(exterior)?;
        for hole in rings.try_iter()?.skip(1) {
            if let Some(h) = clip(&hole?, coords, bounds)? {
                kept.append(h)?;
            }
        }
        output.append(kept)?;
    }
    Ok((output, changed))
}

#[pyfunction]
fn mapgeom_simplify<'py>(ring: &Obj<'py>, tol: f64) -> PyResult<Obj<'py>> {
    let a = as_f64(ring)?;
    if a.len()? <= 4 {
        return Ok(a);
    }
    let array = a.extract::<PyReadonlyArray2<'_, f64>>()?;
    let (data, dim) = values(&array)?;
    let kernel = || core::simplify(&data, dim, tol);
    let output = if data.len() >= 256 {
        ring.py().detach(kernel)
    } else {
        kernel()
    };
    match output {
        Some(points) => matrix(ring.py(), points, dim),
        None => Ok(a),
    }
}

#[pyfunction]
fn mapgeom_simplify_parts<'py>(parts: &Obj<'py>, tol: f64) -> PyResult<List<'py>> {
    let output = PyList::empty(parts.py());
    for part in parts.try_iter()? {
        let rings = PyList::empty(parts.py());
        for ring in part?.try_iter()? {
            rings.append(mapgeom_simplify(&ring?, tol)?)?;
        }
        output.append(rings)?;
    }
    Ok(output)
}
