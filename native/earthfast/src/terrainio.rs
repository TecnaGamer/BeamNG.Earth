//! Adapters for surface.ter_heights and the writable photo/snow layer copy.
mod core;
use self::core::Error;
use numpy::{ndarray::Array2, IntoPyArray, PyArray1, PyArray2};
use pyo3::{
    exceptions::{
        PyIndexError, PyOSError, PyUnicodeDecodeError, PyValueError, PyZeroDivisionError,
    },
    prelude::*,
    types::PyByteArray,
};
use std::{fs::File, io::Read, path::PathBuf};

fn failure(py: Python<'_>, path: &std::path::Path, error: Error) -> PyErr {
    match error {
        Error::Io(e) => {
            let code = match e.kind() {
                std::io::ErrorKind::NotFound => 2,
                std::io::ErrorKind::PermissionDenied => 13,
                _ if cfg!(unix) => match e.raw_os_error() {
                    Some(code) => code,
                    None => return e.into(),
                },
                _ => return e.into(),
            };
            let message = py
                .import("os")
                .and_then(|m| m.call_method1("strerror", (code,)))
                .and_then(|m| m.extract::<String>())
                .unwrap_or_else(|_| e.to_string());
            PyOSError::new_err((code, message, path.to_owned()))
        }
        Error::Header(offset, len) => {
            let message=format!("unpack_from requires a buffer of at least {} bytes for unpacking 4 bytes at offset {offset} (actual buffer size is {len})",offset+4);
            match py
                .import("struct")
                .and_then(|m| m.call_method1("error", (message,)))
            {
                Ok(e) => PyErr::from_value(e),
                Err(e) => e,
            }
        }
        Error::Shape(len, n) => PyValueError::new_err(format!(
            "cannot reshape array of size {len} into shape ({n},{n})"
        )),
        Error::Odd => PyValueError::new_err("buffer size must be a multiple of element size"),
        Error::Name => PyIndexError::new_err("bytearray index out of range"),
        Error::Step => PyZeroDivisionError::new_err("division by zero"),
        Error::Utf8(bytes, e) => match PyUnicodeDecodeError::new_utf8(py, &bytes, e) {
            Ok(err) => PyErr::from_value(err.into_any()),
            Err(err) => err,
        },
        Error::Limit => PyValueError::new_err("invalid terrain file size or material count"),
    }
}

fn open(path: &std::path::Path) -> Result<(File, usize), Error> {
    let file = File::open(&path)?;
    let len = file.metadata()?.len();
    if len > core::MAX_FILE {
        return Err(Error::Limit);
    }
    Ok((file, len as usize))
}

type Sample<'py> = (
    Bound<'py, PyArray2<f64>>,
    usize,
    Bound<'py, PyArray1<isize>>,
);

#[pyfunction]
fn ter_heights(
    py: Python<'_>,
    path: PathBuf,
    base: f64,
    maximum: f64,
    step: isize,
) -> PyResult<Sample<'_>> {
    let sample = py
        .detach(|| {
            let (file, len) = open(&path)?;
            core::sample(file, len, base, maximum, step)
        })
        .map_err(|e| failure(py, &path, e))?;
    let k = sample.indices.len();
    let grid = Array2::from_shape_vec((k, k), sample.heights).expect("one height per sampled cell");
    Ok((
        grid.into_pyarray(py),
        sample.side,
        sample.indices.into_pyarray(py),
    ))
}

type Terrain<'py> = (
    Bound<'py, PyByteArray>,
    usize,
    usize,
    Bound<'py, PyArray2<u8>>,
    Bound<'py, PyArray1<u8>>,
);

#[pyfunction]
fn ter_layers(
    py: Python<'_>,
    path: PathBuf,
    materials: Vec<String>,
    dirt: u8,
    hole: u8,
) -> PyResult<Terrain<'_>> {
    let (mut file, len) = py
        .detach(|| open(&path))
        .map_err(|e| failure(py, &path, e))?;
    let mut decoded = None;
    // The new bytearray stays private until the loader finishes. The caller
    // can patch it in place without another full-file copy.
    let data = PyByteArray::new_with(py, len, |buf| {
        let result = py
            .detach(|| {
                file.read_exact(buf)?;
                core::layers(buf, &materials, dirt, hole)
            })
            .map_err(|e| failure(py, &path, e))?;
        decoded = Some(result);
        Ok(())
    })?;
    let layer = decoded.expect("successful initialization");
    let n = layer.side;
    let grid = Array2::from_shape_vec((n, n), layer.global).expect("one material per sample");
    Ok((
        data,
        n,
        layer.offset,
        grid.into_pyarray(py),
        layer.local.to_vec().into_pyarray(py),
    ))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("TERRAIN_READ_ABI", 1)?;
    m.add_function(wrap_pyfunction!(ter_heights, m)?)?;
    m.add_function(wrap_pyfunction!(ter_layers, m)?)?;
    Ok(())
}
