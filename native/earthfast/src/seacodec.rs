//! Bind the byte-exact sea cell cache. Slot records have a nine-byte
//! stride, so never treat their float fields as aligned Rust slices.
mod core;
use self::core::{Format, Raster};
use numpy::{
    ndarray::Array2, IntoPyArray, PyArray1, PyArray2, PyReadonlyArray1, PyReadonlyArray2,
    PyReadonlyArrayDyn, PyUntypedArrayMethods,
};
use pyo3::{
    exceptions::{PyIndexError, PyValueError},
    prelude::*,
};

type Bytes<'py> = Bound<'py, PyArray1<u8>>;
type Index<'py> = Bound<'py, PyArray2<i32>>;
type Coords<'py> = (PyReadonlyArrayDyn<'py, i64>, PyReadonlyArrayDyn<'py, i64>);

fn invalid() -> PyErr {
    PyValueError::new_err("invalid sea block dimensions")
}

#[pyfunction]
fn sea_pack<'py>(
    py: Python<'py>,
    depth: PyReadonlyArray2<'py, u32>,
    level: PyReadonlyArray2<'py, u32>,
    outline: PyReadonlyArray2<'py, u8>,
    config: (i32, usize, u32),
) -> PyResult<(Bytes<'py>, usize)> {
    let n = depth.shape()[0];
    if depth.shape() != [n, n]
        || level.shape() != [n, n]
        || outline.shape() != [n, n]
        || !depth.is_c_contiguous()
        || !level.is_c_contiguous()
        || !outline.is_c_contiguous()
    {
        return Err(invalid());
    }
    let (magic, block, nan) = config;
    let format = Format { magic, block, nan };
    let (d, z, o) = (depth.as_slice()?, level.as_slice()?, outline.as_slice()?);
    let (bytes, m) = py.detach(|| format.pack(n, d, z, o)).ok_or_else(invalid)?;
    Ok((bytes.into_pyarray(py), m))
}

#[pyfunction]
fn sea_header<'py>(
    py: Python<'py>,
    buf: PyReadonlyArray1<'py, u8>,
    magic: i32,
    block: usize,
) -> PyResult<(Index<'py>, usize, usize)> {
    let format = Format {
        magic,
        block,
        nan: 0,
    };
    let h = format
        .parse(buf.as_slice()?)
        .map_err(PyValueError::new_err)?;
    let idx = Array2::from_shape_vec((h.m, h.m), h.index).map_err(|_| invalid())?;
    Ok((idx.into_pyarray(py), h.start, h.n))
}

#[pyfunction]
fn sea_field<'py>(
    py: Python<'py>,
    index: PyReadonlyArray2<'py, i32>,
    raw: PyReadonlyArray1<'py, u8>,
    block: usize,
    n: usize,
    field: usize,
    coords: Option<Coords<'py>>,
) -> PyResult<Bytes<'py>> {
    let m = index.shape()[0];
    if index.shape()[1] != m || !index.is_c_contiguous() {
        return Err(invalid());
    }
    let raster = Raster {
        index: index.as_slice()?,
        m,
        block,
        raw: raw.as_slice()?,
    };
    let data = if let Some((j, i)) = coords {
        let (j, i) = (j.as_array(), i.as_array());
        if j.shape() != i.shape() {
            return Err(invalid());
        }
        py.detach(|| raster.gather(field, j.iter().copied().zip(i.iter().copied())))
            .ok_or_else(|| PyIndexError::new_err("sea block index out of bounds"))?
    } else {
        py.detach(|| raster.plane(n, field)).ok_or_else(invalid)?
    };
    Ok(data.into_pyarray(py))
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("SEA_CODEC_ABI", 1)?;
    m.add_function(wrap_pyfunction!(sea_pack, m)?)?;
    m.add_function(wrap_pyfunction!(sea_header, m)?)?;
    m.add_function(wrap_pyfunction!(sea_field, m)?)
}
