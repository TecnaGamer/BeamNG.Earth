//! Cloud-Optimised GeoTIFF adapters. Decoding still uses Pillow and zlib. The file is read by the Python callers alone
//! (blocks and lazy table pieces are downloads: no Rust frame may wait for one, test_exit_network.py).
//! The point and pixel loops borrow NumPy memory outside the GIL.
mod core;
use numpy::{
    Element, PyArray1, PyReadonlyArray1, PyReadonlyArray2, PyUntypedArrayMethods,
};
use pyo3::{
    exceptions::{PyIndexError, PyOverflowError, PyValueError},
    prelude::*,
    types::{PyBytes, PyDict, PyList},
};

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("COG_ABI", 1)?;
    m.add_function(wrap_pyfunction!(cog_needed, m)?)?;
    m.add_function(wrap_pyfunction!(cog_sample, m)?)?;
    m.add_function(wrap_pyfunction!(cog_runs, m)?)?;
    m.add_function(wrap_pyfunction!(cog_packbits, m)?)?;
    m.add_function(wrap_pyfunction!(cog_strips, m)?)?;
    Ok(())
}

#[pyfunction]
fn cog_packbits<'py>(py: Python<'py>, data: &[u8], size: isize) -> PyResult<Bound<'py, PyBytes>> {
    let decoded = py
        .detach(|| core::packbits(data, size.max(0) as usize))
        .ok_or_else(|| PyIndexError::new_err("index out of range"))?;
    Ok(PyBytes::new(py, &decoded))
}

#[pyfunction]
fn cog_strips<'py>(
    reader: &Bound<'py, PyAny>,
    parts: &Bound<'py, PyList>,
    last_rows: u32,
) -> PyResult<(Bound<'py, PyBytes>, u32)> {
    let py = reader.py();
    let dt = reader.getattr("dtype")?;
    let layout = core::StripLayout {
        big_endian: reader.getattr("bo")?.eq(">")?,
        width: reader.getattr("tile_w")?.extract()?,
        rows: reader.getattr("tile_h")?.extract()?,
        bits: dt.getattr("itemsize")?.extract::<u16>()? * 8,
        bands: reader.getattr("bands")?.extract()?,
        format: match dt.getattr("kind")?.extract::<char>()? {
            'u' => 1,
            'i' => 2,
            'f' => 3,
            _ => return Err(PyValueError::new_err("unsupported TIFF sample format")),
        },
        compression: reader.getattr("compression_code")?.extract()?,
        predictor: reader.getattr("predictor")?.extract()?,
    };
    let counts = parts
        .iter()
        .map(|part| {
            u32::try_from(part.len()?).map_err(|_| PyOverflowError::new_err("strip too long"))
        })
        .collect::<PyResult<Vec<_>>>()?;
    let (header, height) = layout
        .header(&counts, last_rows)
        .ok_or_else(|| PyOverflowError::new_err("invalid TIFF strip layout"))?;
    // CPython joins directly into the final bytes object. The old bytearray
    // builder held every compressed strip a second time before conversion.
    let buffers = PyList::empty(py);
    buffers.append(PyBytes::new(py, &header))?;
    for part in parts.iter() {
        buffers.append(part)?;
    }
    let bytes = PyBytes::new(py, b"")
        .call_method1("join", (buffers,))?
        .cast_into::<PyBytes>()?;
    Ok((bytes, height))
}

/// (start, end, [(index, offset in the read, length)]) of the blocks (index, file offset, length).
#[pyfunction]
fn cog_runs(blocks: Vec<core::Part>, gap: i64) -> Vec<core::Run> {
    core::groups(blocks, gap)
}

struct Query<'a> {
    layout: core::Layout,
    col: &'a [f64],
    row: &'a [f64],
    linear: bool,
    nodata: Option<f32>,
}

impl Query<'_> {
    fn sample<T: core::Pixel + Element + Sync>(
        &self,
        blocks: &Bound<'_, PyDict>,
    ) -> PyResult<(Vec<f32>, Vec<bool>)> {
        let py = blocks.py();
        let mut arrays = Vec::with_capacity(blocks.len());
        for (id, a) in blocks.iter() {
            let mut array = a.extract::<PyReadonlyArray2<'_, T>>()?;
            if !array.is_c_contiguous() {
                array = py
                    .import("numpy")?
                    .call_method1("ascontiguousarray", (a,))?
                    .extract()?;
            }
            arrays.push((id.extract::<usize>()?, array));
        }
        let mut views = Vec::with_capacity(arrays.len());
        for (id, a) in &arrays {
            views.push((
                *id,
                core::Tile {
                    width: a.shape()[1],
                    data: a.as_slice()?,
                },
            ));
        }
        let tiles = core::Tiles::from_iter(self.layout.count, views.into_iter());
        Ok(py.detach(|| {
            self.layout
                .sample(self.col, self.row, self.linear, self.nodata, &tiles)
        }))
    }
}

type Samples<'py> = (Bound<'py, PyArray1<f32>>, Bound<'py, PyArray1<bool>>);

type Dims = (usize, usize, usize, usize); // image width, height, block width, height

fn layout((width, height, tw, th): Dims, col: &[f64], row: &[f64]) -> PyResult<core::Layout> {
    if col.len() != row.len() {
        return Err(PyValueError::new_err("COG column and row lengths differ"));
    }
    core::Layout::new(width, height, tw, th)
        .ok_or_else(|| PyValueError::new_err("invalid TIFF block dimensions"))
}

/// The blocks under the points, ascending (the caller reads them).
#[pyfunction]
fn cog_needed<'py>(
    py: Python<'py>,
    dims: Dims,
    col: PyReadonlyArray1<'py, f64>,
    row: PyReadonlyArray1<'py, f64>,
    linear: bool,
) -> PyResult<Bound<'py, PyArray1<i64>>> {
    let (col, row) = (col.as_slice()?, row.as_slice()?);
    let layout = layout(dims, col, row)?;
    let ids: Vec<i64> = py.detach(|| {
        let ids = layout.needed(col, row, linear);
        ids.into_iter().map(|id| id as i64).collect()
    });
    Ok(PyArray1::from_vec(py, ids))
}

/// The points' values and validity from the decoded blocks {index: array}.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn cog_sample<'py>(
    py: Python<'py>,
    dims: Dims,
    dtype: &str,
    nodata: Option<f32>,
    col: PyReadonlyArray1<'py, f64>,
    row: PyReadonlyArray1<'py, f64>,
    linear: bool,
    blocks: &Bound<'py, PyDict>,
) -> PyResult<Samples<'py>> {
    let (col, row) = (col.as_slice()?, row.as_slice()?);
    let query = Query {
        layout: layout(dims, col, row)?,
        col,
        row,
        linear,
        nodata,
    };
    let (out, valid) = match dtype {
        "float32" => query.sample::<f32>(blocks)?,
        "float64" => query.sample::<f64>(blocks)?,
        "int8" => query.sample::<i8>(blocks)?,
        "uint8" => query.sample::<u8>(blocks)?,
        "int16" => query.sample::<i16>(blocks)?,
        "uint16" => query.sample::<u16>(blocks)?,
        "int32" => query.sample::<i32>(blocks)?,
        "uint32" => query.sample::<u32>(blocks)?,
        "int64" => query.sample::<i64>(blocks)?,
        "uint64" => query.sample::<u64>(blocks)?,
        _ => return Err(PyValueError::new_err("unsupported TIFF sample type")),
    };
    Ok((PyArray1::from_vec(py, out), PyArray1::from_vec(py, valid)))
}
