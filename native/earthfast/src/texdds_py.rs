//! Thin Python adapter to the standalone installer encoder.
use crate::texdds::{decode_image, derive_map, encode_files, encode_source, FileJob, TEXDDS_ID};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyBytes;

#[pyfunction]
pub fn texture_dds_files(py: Python<'_>, jobs: Vec<FileJob>, threads: usize) -> Vec<String> {
    py.detach(|| encode_files(&jobs, threads))
}

/// One DDS from a source's bytes (format, role and derive as texture_dds_files); threads 0: one per CPU.
#[pyfunction]
#[pyo3(signature = (source, format, role, derive="", threads=0))]
pub fn texture_dds<'py>(
    py: Python<'py>,
    source: &[u8],
    format: &str,
    role: &str,
    derive: &str,
    threads: usize,
) -> PyResult<Bound<'py, PyBytes>> {
    let r = py.detach(|| {
        encode_source(
            source.to_vec(),
            format.to_owned(),
            role.to_owned(),
            derive.to_owned(),
            threads,
        )
    });
    match r {
        Ok(b) => Ok(PyBytes::new(py, &b)),
        Err(e) => Err(PyValueError::new_err(e)),
    }
}

/// (width, height, channels, texels) of a source as the encoder sees it (decoded, the derived map made when derive is
/// given; before the BC4 channel pick and the mips): for the tests and the dev tools.
#[pyfunction]
#[pyo3(signature = (source, derive=""))]
pub fn texture_pixels<'py>(
    py: Python<'py>,
    source: &[u8],
    derive: &str,
) -> PyResult<(usize, usize, usize, Bound<'py, PyBytes>)> {
    let r = py.detach(|| -> Result<(usize, usize, usize, Vec<u8>), String> {
        let (w, h, c, px) = decode_image(source)?;
        if derive.is_empty() {
            return Ok((w, h, c, px));
        }
        let (c, px) = derive_map(w, h, c, &px, derive)?;
        Ok((w, h, c, px))
    });
    let (w, h, c, px) = r.map_err(PyValueError::new_err)?;
    Ok((w, h, c, PyBytes::new(py, &px)))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(texture_dds_files, m)?)?;
    m.add_function(wrap_pyfunction!(texture_dds, m)?)?;
    m.add_function(wrap_pyfunction!(texture_pixels, m)?)?;
    m.add("TEXDDS_ID", TEXDDS_ID)?;
    Ok(())
}
