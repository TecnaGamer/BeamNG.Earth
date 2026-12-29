//! BC7 near terrain uses the same ground-distance curve as BC1 far tiles.
//! The canopy contributes only colour. Keep the floor's averaged AO at
//! every level without constructing a second full-size RGBA image.
use super::{fade_weights, mip_levels_int, mip_levels_nc, Fade};
use numpy::ndarray::{Array3, ArrayView1, ArrayView3};
use numpy::{IntoPyArray, PyArray3, PyReadonlyArray1, PyReadonlyArray3};
use pyo3::{exceptions::PyValueError, prelude::*};

enum Top {
    Floor,
    Canopy,
    Blended(Array3<u8>),
}

// The two images can have different channel counts. Write only RGB
// into the already owned floor mip. At either endpoint no lerp is needed.
fn blend(floor: &mut Array3<u8>, crowns: ArrayView3<u8>, q: u32) {
    let nc = floor.shape()[2];
    let cc = crowns.shape()[2];
    let src = crowns.as_standard_layout();
    let colors = src.as_slice().unwrap().chunks_exact(cc);
    for (a, c) in floor
        .as_slice_mut()
        .unwrap()
        .chunks_exact_mut(nc)
        .zip(colors)
    {
        if q == 0 {
            a[..3].copy_from_slice(&c[..3]);
        } else {
            for i in 0..3 {
                a[i] = ((c[i] as u32 * (256 - q) + a[i] as u32 * q + 128) >> 8) as u8;
            }
        }
    }
}

fn levels(
    floor: ArrayView3<u8>,
    lut: ArrayView1<f32>,
    sharpen: f32,
    (crowns, texel, near, far): Fade,
) -> Result<(Top, Vec<Array3<u8>>), &'static str> {
    let mut lower = mip_levels_int(floor, lut, sharpen);
    let weights: Vec<_> = fade_weights(texel, lower.len() + 1, near, far)
        .into_iter()
        .map(|s| (s * 256.0).round_ties_even() as u32)
        .collect();
    let rgb = floor.shape()[2] == 3;
    if rgb && crowns.shape()[2] != 3 && weights.iter().any(|&q| q > 0 && q < 256) {
        return Err("photo_mix: different image shapes or weight outside 0..256");
    }
    // Levels before the first visible canopy must still be downsampled in
    // linear light, but their sharpened sRGB pixels will never be read.
    if let Some(skip) = weights[1..].iter().position(|&q| q != 256) {
        let canopy = if crowns.shape()[2] == 3 {
            mip_levels_nc::<3>(crowns, lut, sharpen, skip)
        } else {
            mip_levels_nc::<4>(crowns, lut, sharpen, skip)
        };
        for ((a, c), &q) in lower[skip..]
            .iter_mut()
            .zip(canopy)
            .zip(&weights[skip + 1..])
        {
            match q {
                256 => (),
                0 if rgb => *a = c,
                _ => blend(a, c.view(), q),
            }
        }
    }
    let top = match weights[0] {
        256 => Top::Floor,
        0 if rgb => Top::Canopy,
        q => {
            let mut pixels = floor.as_standard_layout().into_owned();
            blend(&mut pixels, crowns, q);
            Top::Blended(pixels)
        }
    };
    Ok((top, lower))
}

#[pyfunction]
fn bc7_fade_mips<'py>(
    py: Python<'py>,
    floor: PyReadonlyArray3<'py, u8>,
    canopy: PyReadonlyArray3<'py, u8>,
    lut: PyReadonlyArray1<'py, f32>,
    sharpen: f32,
    texel: f64,
    near: f64,
    far: f64,
) -> PyResult<Vec<Bound<'py, PyArray3<u8>>>> {
    let (a, c, lut) = (floor.as_array(), canopy.as_array(), lut.as_array());
    if a.is_empty()
        || a.shape()[..2] != c.shape()[..2]
        || !matches!(a.shape()[2], 3 | 4)
        || !matches!(c.shape()[2], 3 | 4)
        || lut.len() != 256
    {
        return Err(PyValueError::new_err(
            "mip_levels_fast: (h, w, 3 | 4) uint8, lut of 256",
        ));
    }
    let (top, lower) = py
        .detach(|| levels(a, lut, sharpen, (c, texel, near, far)))
        .map_err(PyValueError::new_err)?;
    let mut result = Vec::with_capacity(lower.len() + 1);
    result.push(match top {
        Top::Floor => (*floor).clone(),
        Top::Canopy => (*canopy).clone(),
        Top::Blended(image) => image.into_pyarray(py),
    });
    result.extend(lower.into_iter().map(|image| image.into_pyarray(py)));
    Ok(result)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("BC7_FADE_ABI", 1)?;
    m.add_function(wrap_pyfunction!(bc7_fade_mips, m)?)
}

#[cfg(test)]
mod tests {
    use super::*;
    use numpy::ndarray::Array1;

    #[test]
    fn visible_levels_keep_floor_alpha() {
        let floor = Array3::from_shape_fn((64, 64, 4), |(_, _, i)| [130, 60, 30, 243][i]);
        let crowns = Array3::from_shape_fn((64, 64, 3), |(_, _, i)| [31, 121, 95][i]);
        let lut = Array1::from_shape_fn(256, |i| i as f32 / 255.0);
        let (top, lower) = levels(
            floor.view(),
            lut.view(),
            0.0,
            (crowns.view(), 0.5, 1.0, 2.0),
        )
        .unwrap();
        assert!(matches!(top, Top::Floor));
        let a = mip_levels_int(floor.view(), lut.view(), 0.0);
        let c = mip_levels_int(crowns.view(), lut.view(), 0.0);
        assert_eq!(lower.len(), 6);
        assert_eq!(lower[0], a[0]);
        for (i, level) in lower.iter().enumerate().skip(1) {
            for j in 0..3 {
                assert_eq!(level[[0, 0, j]], c[i][[0, 0, j]]);
            }
            assert_eq!(level[[0, 0, 3]], 243);
        }
    }
}
