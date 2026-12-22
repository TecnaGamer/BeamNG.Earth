//! Write a completed block from its disk snapshots. blockgrid keeps these
//! separate from mutable cache entries, so a second full height grid is
//! unnecessary. The Python thread owns all snapshots until the workers join.
mod core;
use super::{
    block_raw, blockstore_put_block, blockstore_put_heights, encode, heights_planes, key32,
    keys_of, path_for, put_height_planes, write_atomic, KIND_BLOCK,
};
use numpy::{PyArray3, PyReadonlyArray2, PyUntypedArrayMethods};
use pyo3::{exceptions::PyValueError, prelude::*, types::PyBytes};
use std::{path::Path, sync::Mutex};

fn put_snapshots(
    py: Python<'_>,
    dir: &str,
    keys: Vec<Vec<u8>>,
    u: &Bound<'_, PyAny>,
    level: i32,
) -> PyResult<(usize, usize)> {
    if keys.is_empty() {
        return Ok((0, 0));
    }
    // _Writer.write also accepts the original 3-D array.
    if u.is_instance_of::<PyArray3<f64>>() {
        return blockstore_put_heights(py, dir, keys, u.extract()?, level);
    }
    let keys = keys_of(&keys)?;
    let chunks = u.extract::<Vec<PyReadonlyArray2<'_, f64>>>()?;
    let n = chunks.first().map_or(0, |a| a.shape()[0]);
    if n == 0
        || n > u16::MAX as usize
        || chunks.len() != keys.len()
        || chunks.iter().any(|x| x.shape() != [n, n])
    {
        return Err(PyValueError::new_err(
            "blockstore: u must be (len(keys), n, n)",
        ));
    }
    let views: Vec<_> = chunks.iter().map(|a| a.as_array()).collect();
    Ok(py.detach(|| {
        put_height_planes(Path::new(dir), &keys, n, level, |i| {
            match views[i].as_slice() {
                Some(values) => heights_planes(values, n),
                // Bound the copy of any strided input to one chunk per worker.
                None => heights_planes(&views[i].iter().copied().collect::<Vec<_>>(), n),
            }
        })
    }))
}

fn put_entry(
    py: Python<'_>,
    dir: &str,
    block: &Bound<'_, PyAny>,
    level: i32,
    ter_hole: Option<u8>,
) -> PyResult<usize> {
    let key = block.get_item(0)?.extract::<Vec<u8>>()?;
    let n = block.get_item(1)?.extract::<usize>()?;
    let pre = block
        .get_item(2)?
        .extract::<Option<PyReadonlyArray2<'_, u8>>>()?;
    let terrain = block.get_item(3)?;
    let metadata = block.get_item(4)?.cast_into::<PyBytes>()?;
    let meta = metadata.as_bytes();
    let Some(hole) = ter_hole else {
        return blockstore_put_block(py, dir, key, n, pre, terrain.extract()?, meta, level);
    };
    let post = terrain.extract::<Option<PyReadonlyArray2<'_, u8>>>()?;
    let key = key32(&key).map_err(PyValueError::new_err)?;
    if n == 0 || n > u16::MAX as usize {
        return Err(PyValueError::new_err("blockstore: bad block side"));
    }
    let index = match &pre {
        Some(a) if a.shape() == [n, n] && a.is_c_contiguous() => Some(a.as_slice()?),
        Some(_) => {
            return Err(PyValueError::new_err(
                "blockstore: idx must be (n, n) contiguous",
            ))
        }
        None => None,
    };
    let after = match &post {
        Some(a) if a.shape() == [n, n] && a.is_c_contiguous() => Some(a.as_slice()?),
        Some(_) => {
            return Err(PyValueError::new_err(
                "blockstore: holes must be (n, n) contiguous",
            ))
        }
        None => None,
    };
    let path = path_for(Path::new(dir), &key, KIND_BLOCK);
    py.detach(|| {
        // Repeated publication of an existing content address needs no
        // material scan, mask allocation or compression.
        if path.exists() {
            return Ok(0);
        }
        let mut raw = block_raw(n, index, None, meta);
        if let Some(pixels) = after {
            core::append_holes(&mut raw, index, pixels, hole);
        }
        let bytes = encode(KIND_BLOCK, n, &key, &raw, level).map_err(PyValueError::new_err)?;
        Ok(write_atomic(&path, &bytes))
    })
}

#[pyclass(frozen, module = "earthfast")]
struct BlockWriter(Mutex<core::State>);

#[pymethods]
impl BlockWriter {
    #[new]
    fn new() -> Self {
        Self(Mutex::default())
    }

    /// None means the root was removed. A nonempty limit requests a prune.
    #[allow(clippy::too_many_arguments)]
    fn write(
        &self,
        py: Python<'_>,
        dir: &str,
        keys: Vec<Vec<u8>>,
        u: &Bound<'_, PyAny>,
        block: Option<&Bound<'_, PyAny>>,
        heights_level: i32,
        block_level: i32,
        ter_hole: Option<u8>,
        max_mb: &Bound<'_, PyAny>,
    ) -> PyResult<Option<(bool, f64)>> {
        let root = Path::new(dir).parent().unwrap_or(Path::new(""));
        if !root.is_dir() {
            return Ok(None);
        }
        let (count, bytes) = put_snapshots(py, dir, keys, u, heights_level)?;
        let entry = match block {
            Some(b) => put_entry(py, dir, b, block_level, ter_hole)?,
            None => 0,
        };
        let limit = max_mb.call0()?.extract::<f64>()? * 1e6;
        let prune = self.0.lock().unwrap().record(count, bytes, entry, limit);
        Ok(Some((prune, limit)))
    }

    fn snapshot(&self) -> (u64, u64, u64, u64, bool) {
        let w = self.0.lock().unwrap();
        (w.chunks, w.blocks, w.bytes, w.written, w.pruning)
    }

    fn pruned(&self) {
        self.0.lock().unwrap().pruning = false;
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("BLOCK_WRITER_ABI", 1)?;
    m.add_class::<BlockWriter>()?;
    Ok(())
}
