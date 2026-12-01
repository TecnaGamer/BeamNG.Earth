//! Exact colours of NIBIO's SRVTRESLAG portrayal. The layer describes the
//! dominant tree group in a stand, not individual species or positions.
use numpy::{PyArray1, PyReadonlyArray1, ToPyArray};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

type Groups = (u8, u8, u8); // spruce, pine and broadleaf display groups

fn group(pixel: &[u8], original: u8, stand: Groups) -> u8 {
    if pixel.len() == 4 && pixel[3] != 255 {
        return original;
    }
    match pixel[..3] {
        [82, 176, 56] => stand.0,
        [205, 170, 101] => stand.1,
        [255, 220, 130] => stand.2,
        _ => original,
    }
}

/// Sample a WMS PNG at Web Mercator tree positions. Only points admitted by
/// the caller's country mask can change. PNG row zero is the northern edge.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn sr16_groups<'py>(
    py: Python<'py>,
    source: &[u8],
    side: u32,
    bounds: (f64, f64, f64, f64),
    x: PyReadonlyArray1<'py, f64>,
    y: PyReadonlyArray1<'py, f64>,
    inside: PyReadonlyArray1<'py, bool>,
    groups: PyReadonlyArray1<'py, u8>,
    table: Vec<Groups>,
) -> PyResult<Bound<'py, PyArray1<u8>>> {
    let (x, y, inside, groups) = (x.as_slice()?, y.as_slice()?, inside.as_slice()?, groups.as_slice()?);
    if x.len() != groups.len() || y.len() != groups.len() || inside.len() != groups.len() {
        return Err(PyValueError::new_err("SR16 point arrays differ in length"));
    }
    let (west, south, east, north) = bounds;
    if ![west, south, east, north].iter().all(|v| v.is_finite()) || west >= east || south >= north {
        return Err(PyValueError::new_err("invalid SR16 bounds"));
    }
    let mut decoder = png::Decoder::new(source);
    decoder.set_transformations(png::Transformations::EXPAND | png::Transformations::STRIP_16);
    let hdr = decoder.read_header_info().map_err(|e| PyValueError::new_err(e.to_string()))?;
    if !(1..=256).contains(&side) || (hdr.width, hdr.height) != (side, side) {
        return Err(PyValueError::new_err("unexpected SR16 raster dimensions"));
    }
    let mut reader = decoder.read_info().map_err(|e| PyValueError::new_err(e.to_string()))?;
    let mut data = vec![0; reader.output_buffer_size()];
    let info = reader.next_frame(&mut data).map_err(|e| PyValueError::new_err(e.to_string()))?;
    let channels = match info.color_type {
        png::ColorType::Rgba => 4,
        png::ColorType::Rgb => 3,
        // Greyscale may be an otherwise valid blank map. It has no tree classes.
        _ => return Ok(groups.to_pyarray(py)),
    };
    let size = f64::from(side);
    let selected: Vec<u8> = (0..groups.len())
        .map(|i| {
            let original = groups[i];
            let Some(&stand) = table.get(usize::from(original)) else { return original };
            let col = (x[i] - west) / (east - west) * size;
            let row = (north - y[i]) / (north - south) * size;
            if !inside[i] || !(0.0..size).contains(&col) || !(0.0..size).contains(&row) {
                return original;
            }
            let offset = (row as usize * side as usize + col as usize) * channels;
            group(&data[offset..offset + channels], original, stand)
        })
        .collect();
    Ok(selected.to_pyarray(py))
}
