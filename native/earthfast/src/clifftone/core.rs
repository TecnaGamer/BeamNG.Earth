//! Rock colour and distant projection attributes. All photo data is supplied by the caller.

/// Balance the light of the mineral field before applying a joint channel limit.
/// Keep each operation at the precision of the photo array.
pub trait Channel: Copy {
    fn balance(rgb: [Self; 3], limit: f64, neutral: Option<f64>) -> [Self; 3];
}

macro_rules! channel {
    ($t:ty) => {
        impl Channel for $t {
            fn balance(mut rgb: [Self; 3], limit: f64, neutral: Option<f64>) -> [Self; 3] {
                if let Some(reference) = neutral {
                    let light = ((rgb[0] + rgb[1] + rgb[2]) / 3.).max(1.);
                    let gain = 207. * (light / reference as Self).sqrt() / light;
                    rgb = rgb.map(|v| v * gain);
                }
                // NumPy maximum propagates a NaN to the common scale.
                if rgb.iter().any(|v| v.is_nan()) {
                    return [Self::NAN; 3];
                }
                let limit = limit as Self;
                let scale = limit / rgb[0].max(rgb[1]).max(rgb[2]).max(limit);
                rgb.map(|v| v * scale)
            }
        }
    };
}
channel!(f32);
channel!(f64);

pub fn balance<T: Channel>(rows: &[[T; 3]], limit: f64, neutral: Option<f64>) -> Vec<[T; 3]> {
    rows.iter()
        .map(|&rgb| T::balance(rgb, limit, neutral))
        .collect()
}

/// On byte images the two additions precede conversion to floating point.
pub fn balance_bytes(rows: &[[u8; 3]], limit: f64, neutral: Option<f64>) -> Vec<[f64; 3]> {
    rows.iter()
        .map(|&row| {
            let mut rgb = row.map(f64::from);
            if let Some(reference) = neutral {
                let sum = row[0].wrapping_add(row[1]).wrapping_add(row[2]);
                let light = (f64::from(sum) / 3.).max(1.);
                let gain = 207. * (light / reference).sqrt() / light;
                rgb = rgb.map(|v| v * gain);
            }
            f64::balance(rgb, limit, None)
        })
        .collect()
}

pub enum Layer<'a> {
    Wall { bands: &'a [f64], factor: f64 },
    Cut { up: &'a [f64] },
}

pub struct Paint {
    pub colors: Vec<[f64; 4]>,
    pub fade: Vec<[f64; 2]>,
}

/// Input photo channels are already encoded on a 0..255 scale. A narrow cut
/// keeps more of the photograph at the lip, without changing the detail fade.
pub fn project(
    photo: &[[f64; 3]],
    target: &[[f64; 3]],
    weight: &[f64],
    layer: Layer<'_>,
) -> Option<Paint> {
    project_typed(photo, target, weight, layer, false, false)
}

/// Preserve the original operand precision before mixing with the RGB channels.
pub fn project_typed(
    photo: &[[f64; 3]],
    target: &[[f64; 3]],
    weight: &[f64],
    layer: Layer<'_>,
    single_weight: bool,
    single_up: bool,
) -> Option<Paint> {
    let n = weight.len();
    let values = match layer {
        Layer::Wall { bands, .. } => bands,
        Layer::Cut { up } => up,
    };
    if photo.len() != n || target.len() != n || values.len() != n {
        return None;
    }
    let mut colors = Vec::with_capacity(n);
    let mut fade = Vec::with_capacity(n);
    for i in 0..n {
        let w = weight[i];
        let (gain, rgb) = match layer {
            Layer::Wall { bands, factor } => {
                let tint = target[i].map(|c| c * bands[i]);
                (w, f64::balance(tint, 255. / factor, None))
            }
            Layer::Cut { up } => {
                let ramp = if single_up {
                    ((0.59 - up[i] as f32) / 0.28).clamp(0.12, 1.) as f64
                } else {
                    ((0.59 - up[i]) / 0.28).clamp(0.12, 1.)
                };
                let gain = if single_weight && single_up {
                    (w as f32 * ramp as f32) as f64
                } else {
                    w * ramp
                };
                (gain, target[i])
            }
        };
        let single_gain = single_weight && (matches!(layer, Layer::Wall { .. }) || single_up);
        let photo_gain = if single_gain {
            (1_f32 - gain as f32) as f64
        } else {
            1. - gain
        };
        let mut rgba = [255.; 4];
        for j in 0..3 {
            // Keep the products separate. Retain NaNs for the caller’s byte cast.
            rgba[j] = (photo[i][j] * photo_gain + gain * rgb[j])
                .round_ties_even()
                .clamp(0., 255.);
        }
        colors.push(rgba);
        fade.push([0.5 * w, 0.5]);
    }
    Some(Paint { colors, fade })
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn stone_and_joint_scale() {
        // The original multiply after division lands one ULP below 207.
        assert_eq!(
            balance(&[[151_f64; 3]], 230., Some(151.)),
            [[207_f64.next_down(); 3]]
        );
        assert_eq!(
            balance(&[[460_f32, 230., 46.]], 230., None),
            [[230., 115., 23.]]
        );
        assert_eq!(balance_bytes(&[[151; 3]], 230., Some(151.)), [[230.; 3]]);
    }
    #[test]
    fn high_wall_keeps_hue() {
        let p = project(
            &[[0.; 3]],
            &[[255., 128., 32.]],
            &[1.],
            Layer::Wall {
                bands: &[2.],
                factor: 1.6,
            },
        )
        .unwrap();
        assert_eq!(p.colors, [[159., 80., 20., 255.]]);
        assert_eq!(p.fade, [[0.5, 0.5]]);
    }
    #[test]
    fn shallow_cut_keeps_fade() {
        let p = project(
            &[[0.; 3]],
            &[[100., 200., 50.]],
            &[0.5],
            Layer::Cut { up: &[1.] },
        )
        .unwrap();
        assert_eq!(p.colors, [[6., 12., 3., 255.]]);
        assert_eq!(p.fade, [[0.25, 0.5]]);
    }
    #[test]
    fn half_ties_and_bad_lengths() {
        let cut = || Layer::Cut { up: &[0.] };
        assert_eq!(
            project(&[[0.5, 1.5, 254.5]], &[[0.; 3]], &[0.], cut())
                .unwrap()
                .colors,
            [[0., 2., 254., 255.]]
        );
        assert!(project(&[], &[], &[], cut()).is_none());
    }
}
