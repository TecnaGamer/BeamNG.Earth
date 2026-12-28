//! BCD1: a single-hop z14 update. The caller pins the patch digest independently.
//! Neither the patch nor a previous release goes into the new cell's read path.
use crate::cip::parse_head;
use pyo3::{exceptions::PyValueError, prelude::*, types::PyBytes};
use sha2::{Digest, Sha256};

const CELL: usize = 8 << 20;
const RAW: usize = 32 << 20;
const KEY: usize = 24;
const PREFIX: usize = KEY + 64;

fn unpack<'a>(cell: &'a [u8], dict: &[u8]) -> Result<(&'a [u8], Vec<u8>), &'static str> {
    if cell.len() > CELL || cell.len() < 8 || u16::from_le_bytes([cell[6], cell[7]]) > 256 {
        return Err("bad cell size or section count");
    }
    let h = parse_head(cell).map_err(|_| "invalid CIP directory")?;
    let n: u64 = h.secs.iter().map(|s| u64::from(s.3)).sum();
    if n > RAW as u64 {
        return Err("oversized cell");
    }
    let (dir, body) = cell.split_at(h.body);
    if zstd::zstd_safe::find_frame_compressed_size(body).ok() != Some(body.len()) {
        return Err("expected exactly one frame");
    }
    let mut decoder =
        zstd::bulk::Decompressor::with_dictionary(dict).map_err(|_| "invalid base")?;
    decoder.window_log_max(25).map_err(|_| "window limit")?;
    let raw = decoder
        .decompress(body, n as usize)
        .map_err(|_| "bad frame")?;
    if raw.len() != n as usize {
        return Err("wrong cell size");
    }
    Ok((dir, raw))
}

fn digest(dir: &[u8], raw: &[u8]) -> [u8; 32] {
    Sha256::new()
        .chain_update(dir)
        .chain_update(raw)
        .finalize()
        .into()
}

fn check(key: &[u8]) -> Result<(), &'static str> {
    if key.len() != KEY
        || &key[..4] != b"BCD1"
        || key[5] >= 64
        || key[7] >= 64
        || key[8..16] == key[16..]
    {
        return Err("invalid z14 cell or build pair");
    }
    Ok(())
}

fn make(base: &[u8], target: &[u8], key: &[u8]) -> Result<Vec<u8>, &'static str> {
    check(key)?;
    let (old, before) = unpack(base, &[])?;
    let (new, after) = unpack(target, &[])?;
    let mut out = key.to_vec();
    out.extend(digest(old, &before));
    out.extend(digest(new, &after));
    out.extend_from_slice(new);
    let mut enc = zstd::bulk::Compressor::with_dictionary(5, &before).map_err(|_| "dictionary")?;
    out.extend(enc.compress(&after).map_err(|_| "encode")?);
    if out.len() > CELL + PREFIX {
        return Err("oversized patch");
    }
    Ok(out)
}

fn apply<'a>(
    base: &[u8],
    patch: &'a [u8],
    key: &[u8],
    expected: &[u8],
) -> Result<(&'a [u8], Vec<u8>), &'static str> {
    check(key)?;
    if patch.len() <= PREFIX
        || patch.len() > CELL + PREFIX
        || &patch[..KEY] != key
        || &Sha256::digest(patch)[..] != expected
    {
        return Err("patch identity");
    }
    let (old, before) = unpack(base, &[])?;
    if digest(old, &before) != patch[KEY..KEY + 32] {
        return Err("base identity");
    }
    let (new, after) = unpack(&patch[PREFIX..], &before)?;
    drop(before);
    if digest(new, &after) != patch[KEY + 32..PREFIX] {
        return Err("target identity");
    }
    // Only the local cache encoding changes. Keep the old encoder as a
    // fallback near the file cap so a larger frame never costs a full retry.
    let limit = CELL - new.len();
    let mut frame = zstd::bulk::compress(&after, 1).map_err(|_| "encode")?;
    if frame.len() > limit {
        frame = zstd::bulk::compress(&after, 3).map_err(|_| "encode")?;
        if frame.len() > limit {
            return Err("oversized restored cell");
        }
    }
    Ok((new, frame))
}

#[pyfunction]
fn cip_make_delta<'py>(
    py: Python<'py>,
    base: &[u8],
    target: &[u8],
    key: &[u8],
) -> PyResult<Bound<'py, PyBytes>> {
    let bytes = py
        .detach(|| make(base, target, key))
        .map_err(PyValueError::new_err)?;
    Ok(PyBytes::new(py, &bytes))
}

#[pyfunction]
fn cip_apply_delta<'py>(
    py: Python<'py>,
    base: &[u8],
    patch: &[u8],
    key: &[u8],
    expected: &[u8],
) -> PyResult<Bound<'py, PyBytes>> {
    let (directory, frame) = py
        .detach(|| apply(base, patch, key, expected))
        .map_err(PyValueError::new_err)?;
    // Assemble directly into the returned bytes, without a second cell-sized copy.
    PyBytes::new_with(py, directory.len() + frame.len(), |buf| {
        let (head, body) = buf.split_at_mut(directory.len());
        head.copy_from_slice(directory);
        body.copy_from_slice(&frame);
        Ok(())
    })
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(cip_make_delta, m)?)?;
    m.add_function(wrap_pyfunction!(cip_apply_delta, m)?)?;
    m.add("CIP_DELTA_ABI", 1)
}
