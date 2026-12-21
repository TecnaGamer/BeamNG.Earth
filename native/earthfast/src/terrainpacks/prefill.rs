//! Terrain prefill packs use the stored bytes, including for sRGB colour.
//! Keep the foreground gate between levels in server/terrainprefill.py.
use numpy::{IntoPyArray, PyArray3, PyReadonlyArray3};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

fn pack(color: bool, [a, b, c, d]: [&[u8]; 4]) -> Vec<u8> {
    let mut result = Vec::with_capacity(a.len() / 3 * 4);
    if color {
        // Base colour RGB and the red channel of the AO map.
        for (rgb, ao) in a.chunks_exact(3).zip(d.chunks_exact(3)) {
            result.extend_from_slice(&[rgb[0], rgb[1], rgb[2], ao[0]]);
        }
    } else {
        // Roughness, height, normal X and normal Y.
        for ((r, h), (x, y)) in a
            .chunks_exact(3)
            .zip(b.chunks_exact(3))
            .zip(c.chunks_exact(3).zip(d.chunks_exact(3)))
        {
            result.extend_from_slice(&[r[0], h[0], x[0], y[1]]);
        }
    }
    result
}

fn half(image: &[u8], width: usize) -> Vec<u8> {
    let stride = width * 4;
    let mut out = Vec::with_capacity(image.len() / 4);
    for rows in image.chunks_exact(2 * stride) {
        let (top, bottom) = rows.split_at(stride);
        for (a, b) in top.chunks_exact(8).zip(bottom.chunks_exact(8)) {
            // Widen only the four samples in use. Round half up at every
            // level before the next downsample, just like the game packs.
            let pixel: [u8; 4] = std::array::from_fn(|i| {
                ((a[i] as u16 + a[i + 4] as u16 + b[i] as u16 + b[i + 4] as u16 + 2) >> 2) as u8
            });
            out.extend_from_slice(&pixel);
        }
    }
    out
}

#[pyfunction]
fn terrain_pack_rgba<'py>(
    py: Python<'py>,
    color: bool,
    images: [PyReadonlyArray3<'py, u8>; 4],
) -> PyResult<Bound<'py, PyArray3<u8>>> {
    let views = images.each_ref().map(|i| i.as_array());
    let (h, w, ch) = views[0].dim();
    if ch != 3 || views.iter().any(|v| v.dim() != (h, w, 3)) {
        return Err(PyValueError::new_err("expected four matching RGB images"));
    }
    // The private decoded images are immutable for this call. Borrow
    // contiguous inputs directly, including repeated colour/normal sources.
    let planes = views.each_ref().map(|v| v.as_standard_layout());
    let bytes = planes.each_ref().map(|v| v.as_slice().unwrap());
    let rgba = py.detach(|| pack(color, bytes));
    Ok(numpy::ndarray::Array3::from_shape_vec((h, w, 4), rgba)
        .unwrap()
        .into_pyarray(py))
}

#[pyfunction]
fn terrain_box_mip<'py>(
    py: Python<'py>,
    image: PyReadonlyArray3<'py, u8>,
) -> PyResult<Bound<'py, PyArray3<u8>>> {
    let view = image.as_array();
    let (h, w, ch) = view.dim();
    if h != w || !w.is_power_of_two() || w < 2 || ch != 4 {
        return Err(PyValueError::new_err(
            "expected a square power-of-two RGBA image of at least 2x2",
        ));
    }
    let layout = view.as_standard_layout();
    let data = layout.as_slice().unwrap();
    let rgba = py.detach(|| half(data, w));
    Ok(
        numpy::ndarray::Array3::from_shape_vec((h / 2, w / 2, 4), rgba)
            .unwrap()
            .into_pyarray(py),
    )
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("TERRAIN_PREFILL_ABI", 1)?;
    m.add_function(wrap_pyfunction!(terrain_pack_rgba, m)?)?;
    m.add_function(wrap_pyfunction!(terrain_box_mip, m)?)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn channel_selection() {
        let sources: [&[u8]; 4] = [&[1, 2, 3], &[4, 5, 6], &[7, 8, 9], &[10, 11, 12]];
        assert_eq!(pack(true, sources), [1, 2, 3, 10]);
        assert_eq!(pack(false, sources), [1, 4, 7, 11]);
    }

    #[test]
    fn mip_rounds_ties_up_without_overflow() {
        assert_eq!(
            half(&[1, 2, 3, 255, 0, 0, 0, 255, 0, 0, 0, 255, 0, 0, 0, 255], 2),
            [0, 1, 1, 255]
        );
    }
}
