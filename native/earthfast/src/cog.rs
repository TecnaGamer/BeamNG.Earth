//! Cloud-Optimised GeoTIFF adapters. Decoding still uses Pillow and zlib.
//! The point and pixel loops borrow NumPy memory outside the GIL.
mod core;
use numpy::{
    Element, PyArray1, PyArrayMethods, PyReadonlyArray1, PyReadonlyArray2, PyUntypedArrayMethods,
};
use pyo3::{
    exceptions::{PyIndexError, PyOverflowError, PyValueError},
    prelude::*,
    types::{PyBytes, PyDict, PyList},
};

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("COG_ABI", 1)?;
    m.add_function(wrap_pyfunction!(cog_sample, m)?)?;
    m.add_function(wrap_pyfunction!(cog_table, m)?)?;
    m.add_function(wrap_pyfunction!(cog_blocks, m)?)?;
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

#[pyfunction]
fn cog_runs(reader: &Bound<'_, PyAny>, indices: Vec<usize>, gap: i64) -> PyResult<Vec<core::Run>> {
    let counts = reader.getattr("counts")?;
    let offsets = reader.getattr("offsets")?;
    let mut blocks = Vec::with_capacity(indices.len());
    for i in indices {
        // Preserve lazy table read order. A zero-length tile should never
        // force a fetch of a piece of the file-offset table.
        let n = counts.get_item(i)?.extract::<i64>()?;
        if n > 0 {
            blocks.push((i, offsets.get_item(i)?.extract()?, n));
        }
    }
    Ok(core::groups(blocks, gap))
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

#[pyfunction]
fn cog_sample<'py>(
    reader: &Bound<'py, PyAny>,
    col: PyReadonlyArray1<'py, f64>,
    row: PyReadonlyArray1<'py, f64>,
    linear: bool,
) -> PyResult<Samples<'py>> {
    let py = reader.py();
    let (col, row) = (col.as_slice()?, row.as_slice()?);
    if col.len() != row.len() {
        return Err(PyValueError::new_err("COG column and row lengths differ"));
    }
    let dim = |name: &str| reader.getattr(name)?.extract::<usize>();
    let layout = core::Layout::new(
        dim("width")?,
        dim("height")?,
        dim("tile_w")?,
        dim("tile_h")?,
    )
    .ok_or_else(|| PyValueError::new_err("invalid TIFF block dimensions"))?;
    let ids = py.detach(|| layout.needed(col, row, linear));
    if ids.is_empty() {
        return Ok((
            PyArray1::from_vec(py, vec![0.; col.len()]),
            PyArray1::from_vec(py, vec![false; col.len()]),
        ));
    }
    // Reading both lazy tables once in ascending order matters for large
    // remote files. _blocks then handles the tile cache and decoding.
    let idx = PyArray1::from_vec(py, ids);
    let select = |name: &str| {
        reader
            .getattr(name)?
            .get_item(&idx)?
            .extract::<PyReadonlyArray1<'py, i64>>()
    };
    let counts = select("counts")?;
    let offsets = select("offsets")?;
    let ids = idx.readonly();
    let present = ids
        .as_slice()?
        .iter()
        .zip(counts.as_slice()?)
        .zip(offsets.as_slice()?)
        .filter_map(|((&id, &n), &offset)| (n > 0 && offset > 0).then_some(id))
        .collect::<Vec<_>>();
    let blocks = reader
        .call_method1("_blocks", (present,))?
        .cast_into::<PyDict>()?;
    let query = Query {
        layout,
        col,
        row,
        linear,
        nodata: reader.getattr("nodata")?.extract()?,
    };
    let (out, valid) = match reader
        .getattr("dtype")?
        .getattr("name")?
        .extract::<String>()?
        .as_str()
    {
        "float32" => query.sample::<f32>(&blocks)?,
        "float64" => query.sample::<f64>(&blocks)?,
        "int8" => query.sample::<i8>(&blocks)?,
        "uint8" => query.sample::<u8>(&blocks)?,
        "int16" => query.sample::<i16>(&blocks)?,
        "uint16" => query.sample::<u16>(&blocks)?,
        "int32" => query.sample::<i32>(&blocks)?,
        "uint32" => query.sample::<u32>(&blocks)?,
        "int64" => query.sample::<i64>(&blocks)?,
        "uint64" => query.sample::<u64>(&blocks)?,
        _ => return Err(PyValueError::new_err("unsupported TIFF sample type")),
    };
    Ok((PyArray1::from_vec(py, out), PyArray1::from_vec(py, valid)))
}

#[pyfunction]
fn cog_table<'py>(
    table: &Bound<'py, PyAny>,
    ids: PyReadonlyArray1<'py, i64>,
    per: i64,
) -> PyResult<Bound<'py, PyArray1<i64>>> {
    let py = table.py();
    if per <= 0 {
        return Err(PyValueError::new_err("invalid TIFF table piece length"));
    }
    let ids = ids.as_slice()?;
    let pieces = py.detach(|| core::pieces(ids, per));
    let mut out = vec![0i64; ids.len()];
    for (key, indices) in pieces {
        let array = table
            .call_method1("_piece", (key,))?
            .extract::<PyReadonlyArray1<'py, i64>>()?;
        let values = array.as_slice()?;
        for (dest, i) in indices {
            out[dest] = *values.get(i).ok_or_else(|| {
                PyIndexError::new_err(format!(
                    "index {i} is out of bounds for axis 0 with size {}",
                    values.len()
                ))
            })?;
        }
    }
    Ok(PyArray1::from_vec(py, out))
}

/// Keep the original order of cache gets, remote requests and cache puts.
/// The uncompressed arrays borrow the Python decoder's storage. Only the
/// current batch needs separate compressed bytes.
#[pyfunction]
fn cog_blocks<'py>(
    reader: &Bound<'py, PyAny>,
    indices: Vec<usize>,
    gap: i64,
    batch_size: usize,
) -> PyResult<Bound<'py, PyDict>> {
    let py = reader.py();
    let remote = reader.getattr("remote")?;
    let level = reader.getattr("level")?;
    let cache = reader.getattr("tiles")?;
    let key = |id: usize| (&remote, &level, id);
    let got = PyDict::new(py);
    let mut need = Vec::new();
    for id in indices {
        if !cache.is_none() {
            let tile = cache.call_method1("get", (key(id),))?;
            if !tile.is_none() {
                got.set_item(id, tile)?;
                continue;
            }
        }
        need.push(id);
    }
    if need.is_empty() {
        return Ok(got);
    }
    let compression = reader.getattr("compression")?;
    let batch = reader.getattr("stripped")?.is_truthy()?
        && (compression.eq("libtiff")?
            || (reader.getattr("predictor")?.eq(2)?
                && reader.getattr("dtype")?.getattr("kind")?.eq("f")?
                && !compression.eq("jpeg")?));
    for (start, end, group) in cog_runs(reader, need, gap)? {
        let blob = remote
            .call_method1("read", (start, end, reader.getattr("kind")?))?
            .cast_into::<PyBytes>()?;
        reader.setattr("reads", reader.getattr("reads")?.add(1)?)?;
        let part = |k: usize| {
            let (_, off, count) = group[k];
            let data = blob.as_bytes();
            let start = (off as usize).min(data.len());
            let end = start.saturating_add(count as usize).min(data.len());
            if start == 0 && end == data.len() {
                blob.clone()
            } else {
                PyBytes::new(py, &data[start..end])
            }
        };
        let mut decoded = vec![None; group.len()];
        if batch && group.len() > 1 {
            let height = reader.getattr("height")?.extract()?;
            let rows = reader.getattr("tile_h")?.extract()?;
            if rows == 0 || batch_size == 0 {
                return Err(PyValueError::new_err("invalid TIFF strip batch dimensions"));
            }
            let full = core::batch_positions(&group, height, rows);
            for chunk in full.chunks(batch_size) {
                let parts = PyList::new(py, chunk.iter().map(|&k| part(k)))?;
                let arrays = reader.call_method1("_libtiff_many", (parts, rows))?;
                for (&k, tile) in chunk.iter().zip(arrays.try_iter()?) {
                    decoded[k] = Some(tile?);
                }
            }
        }
        for (k, (id, _, _)) in group.iter().copied().enumerate() {
            let tile = match decoded[k].take() {
                Some(tile) => tile,
                None => reader.call_method1("_decode", (part(k), id))?,
            };
            if !cache.is_none() {
                cache.call_method1("put", (key(id), &tile))?;
            }
            got.set_item(id, tile)?;
        }
    }
    Ok(got)
}
