//! CPU BC7 and terrain DDS assembly. A private Python bytes allocation
//! holds the complete result, including all mip levels and optional header.
mod core;
pub(crate) use core::header;
use numpy::{IntoPyArray, PyArray3, PyReadonlyArray3};
use pyo3::exceptions::{PyOverflowError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyBytes;

fn too_large() -> PyErr {
    PyOverflowError::new_err("BC7 image too large")
}

#[pyfunction]
fn bc7_header(
    py: Python<'_>,
    w: u32,
    h: u32,
    levels: u32,
    dxgi: u32,
) -> PyResult<Bound<'_, PyBytes>> {
    Ok(PyBytes::new(
        py,
        &header(w, h, levels, dxgi).ok_or_else(too_large)?,
    ))
}

#[pyfunction]
fn bc7_decode<'py>(
    py: Python<'py>,
    data: &[u8],
    w: usize,
    h: usize,
) -> PyResult<Bound<'py, PyArray3<u8>>> {
    let need = core::size(w, h).ok_or_else(too_large)?;
    if data.len() < need || data.len() % 16 != 0 {
        return Err(PyValueError::new_err("incomplete BC7 blocks"));
    }
    w.checked_mul(h)
        .and_then(|v| v.checked_mul(4))
        .filter(|&v| v <= isize::MAX as usize)
        .ok_or_else(too_large)?;
    let out = py.detach(|| core::decode(&data[..need], w, h));
    Ok(numpy::ndarray::Array3::from_shape_vec((h, w, 4), out)
        .map_err(|_| too_large())?
        .into_pyarray(py))
}

#[pyfunction]
fn bc7_encode<'py>(
    py: Python<'py>,
    img: PyReadonlyArray3<'py, u8>,
) -> PyResult<Bound<'py, PyBytes>> {
    encode_levels(py, &[img], None, None)
}

#[pyfunction(signature=(levels, dds=None, after_band=None))]
fn bc7_encode_chain<'py>(
    py: Python<'py>,
    levels: Vec<PyReadonlyArray3<'py, u8>>,
    dds: Option<(u32, u32, u32)>,
    after_band: Option<&Bound<'py, PyAny>>,
) -> PyResult<Bound<'py, PyBytes>> {
    encode_levels(py, &levels, dds, after_band)
}

fn encode_levels<'py>(
    py: Python<'py>,
    levels: &[PyReadonlyArray3<'py, u8>],
    dds: Option<(u32, u32, u32)>,
    after_band: Option<&Bound<'py, PyAny>>,
) -> PyResult<Bound<'py, PyBytes>> {
    let head = if let Some((w, h, format)) = dds {
        Some(
            header(
                w,
                h,
                levels.len().try_into().map_err(|_| too_large())?,
                format,
            )
            .ok_or_else(too_large)?,
        )
    } else {
        None
    };
    let mut len = if head.is_some() { core::HEADER_LEN } else { 0 };
    for image in levels {
        let (h, w, ch) = image.as_array().dim();
        if !matches!(ch, 3 | 4) {
            return Err(PyValueError::new_err("expected an RGB or RGBA image"));
        }
        len = len
            .checked_add(core::size(w, h).ok_or_else(too_large)?)
            .filter(|&v| v <= isize::MAX as usize)
            .ok_or_else(too_large)?;
    }
    PyBytes::new_with(py, len, |out| {
        let mut offset = 0;
        if let Some(head) = head {
            out[..head.len()].copy_from_slice(&head);
            offset = head.len();
        }
        for image in levels {
            let view = image.as_array();
            let (h, w, ch) = view.dim();
            if w == 0 || h == 0 {
                continue;
            }
            let layout = view.as_standard_layout();
            let src = layout.as_slice().unwrap();
            let size = core::size(w, h).unwrap();
            let dst = &mut out[offset..offset + size];
            offset += size;
            // Keep prefill below the 2048-block thread threshold. As before,
            // only a split level yields, including after its last band.
            let cols = w.div_ceil(4);
            let rows = (2047 / cols).max(1);
            if let Some(callback) = after_band.filter(|_| h.div_ceil(4) > rows) {
                for (i, band) in dst.chunks_mut(rows * cols * 16).enumerate() {
                    py.detach(|| core::encode(src, w, h, ch, i * rows, band));
                    callback.call0()?;
                }
            } else {
                py.detach(|| core::encode(src, w, h, ch, 0, dst));
            }
        }
        Ok(())
    })
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("BC7_CODEC_ABI", 1)?;
    m.add_function(wrap_pyfunction!(bc7_encode, m)?)?;
    m.add_function(wrap_pyfunction!(bc7_header, m)?)?;
    m.add_function(wrap_pyfunction!(bc7_decode, m)?)?;
    m.add_function(wrap_pyfunction!(bc7_encode_chain, m)?)?;
    Ok(())
}
