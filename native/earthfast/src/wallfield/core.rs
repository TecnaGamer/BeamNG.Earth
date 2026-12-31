//! Wall opacity and clearance after the terrain and road exclusions.
//! All arrays are row-major. Tile neighbours supply the same samples in the halo.

/// Erode by one half-cell at a time. On odd passes the remaining
/// samples fall on vertices. Accumulate those before discarding the halo.
pub fn edge_field(mask: &[bool], n: usize, feather: usize) -> Option<(usize, Vec<u8>)> {
    if feather == 0 || feather > 255 || n.checked_mul(n)? != mask.len() {
        return None;
    }
    let end = 2 * feather - 1;
    let side = n.checked_sub(end)?;
    let mut out = vec![0; side * side];
    let mut cells = mask.to_vec();
    for radius in 1..=end {
        let width = n - radius;
        for y in 0..width {
            for x in 0..width {
                let i = y * n + x;
                // In row order the other three corners are still from the previous pass.
                cells[i] = cells[i] && cells[i + 1] && cells[i + n] && cells[i + n + 1];
            }
        }
        if radius % 2 == 1 {
            let pad = (width - side) / 2;
            for y in 0..side {
                let row = (y + pad) * n + pad;
                for x in 0..side {
                    out[y * side + x] += u8::from(cells[row + x]);
                }
            }
        }
    }
    Some((side, out))
}

// Filter the signed response and its border count together. Transposing
// after each pass preserves the vertical-then-horizontal order of the sums.
fn smooth(src: &[[f64; 2]], rows: usize, cols: usize, k: [f64; 3]) -> Vec<[f64; 2]> {
    let mut dst = vec![[0.; 2]; (rows - 4) * cols];
    for y in 2..rows - 2 {
        for x in 0..cols {
            let i = y * cols + x;
            dst[x * (rows - 4) + y - 2] = std::array::from_fn(|j| {
                k[0] * src[i][j]
                    + k[1] * (src[i - cols][j] + src[i + cols][j])
                    + k[2] * (src[i - 2 * cols][j] + src[i + 2 * cols][j])
            });
        }
    }
    dst
}

/// Measure whether the wall meets solid ground at its lower edge. Bends
/// use two cells each way so that alternating stair corners agree.
pub fn foot(
    mask: &[bool],
    n: usize,
    h: &[f64],
    step: &[f64],
    kernel: [f64; 3],
    range: [f64; 2],
) -> Option<(usize, Vec<f64>)> {
    let w = n.checked_add(3)?;
    if n < 5
        || n.checked_mul(n)? != mask.len()
        || w.checked_mul(w)? != h.len()
        || step.len() != n - 1
    {
        return None;
    }
    let inner = n - 1;
    let mut field = vec![[0.; 2]; inner * inner];
    for y in 0..inner {
        for x in 0..inner {
            let i = y * n + x;
            let [a, b, c, d] = [i, i + 1, i + n, i + n + 1].map(|j| i8::from(mask[j]));
            let count = a + b + c + d;
            if count == 0 || count == 4 {
                continue;
            }
            let p = (y + 2) * w + x + 2;
            let bend = h[p + 2] + h[p - 2] + h[p + 2 * w] + h[p - 2 * w] - 4. * h[p];
            let east = f64::from(b + d - a - c);
            let north = f64::from(c + d - a - b);
            let fall = east * (h[p + 1] - h[p - 1]) + north * (h[p + w] - h[p - w]);
            let value = ((bend + 0.5 * fall) / (2. * step[y])).clamp(-1., 1.);
            field[y * inner + x] = [if value.is_nan() { 0. } else { value }, 1.];
        }
    }
    let side = inner - 4;
    let rows = smooth(&field, inner, inner, kernel);
    let result = smooth(&rows, inner, side, kernel)
        .into_iter()
        .map(|[value, count]| {
            let ratio = value / count.max(1e-9);
            ((ratio - range[0]) / (range[1] - range[0])).clamp(0., 1.)
        })
        .collect();
    Some((side, result))
}

fn vertical(up: f64) -> f64 {
    ((0.17 - up) / 0.10).clamp(0., 1.)
}

pub fn coverage(up: f64, shelf: f64) -> f64 {
    let a = ((0.985 - up) / shelf).clamp(0., 1.);
    (a * (a * (3. - 2. * a))).max(vertical(up))
}

pub fn offset(up: f64, step: f64, cap: f64) -> f64 {
    let base = 1.75 * ((1. - up) / 0.18).clamp(0., 1.);
    let limit = cap - 1.75 - 1.1 * ((up - 0.10) / 0.10).clamp(0., 1.);
    base + ((0.62 - up) / 0.19).clamp(0., 1.) * (0.5 * step).min(limit)
}

pub struct Skin {
    pub shelf: f64,
    pub grounded: f64,
    pub dive: f64,
    pub dive_sag: f64,
    pub sag_is_f32: bool,
    pub foot_lift: f64,
}
impl Skin {
    // Clamp and add the border depth at the source grid precision before
    // mixing with the float64 upright fraction.
    fn border_depth(&self, sag: f64) -> f64 {
        if self.sag_is_f32 {
            f64::from(self.dive as f32 + (0.125 * sag as f32).min(self.dive_sag as f32))
        } else {
            self.dive + (0.125 * sag).min(self.dive_sag)
        }
    }

    /// Return opacity and normal displacement. A crest dives below the
    /// ground. A lower edge instead fades on the ground and lifts over one cell.
    pub fn vertex(
        &self,
        steps: u8,
        up: f64,
        slope: f64,
        full: f64,
        sag: f64,
        foot: f64,
    ) -> (f64, f64) {
        let weight = coverage(slope, self.shelf);
        let face = if weight < 1. {
            full.min(self.grounded * up)
        } else {
            full
        };
        let upright = vertical(up);
        let (lift, clear, share) = match steps {
            0 => (
                upright * face - (1. - upright) * self.border_depth(sag),
                upright.min(weight),
                0_f64,
            ),
            1 => (face, weight, self.foot_lift),
            _ => (face, weight, 1.),
        };
        let low = share.max(upright) * face;
        (weight + foot * (clear - weight), lift + foot * (low - lift))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn hole_feathers_on_both_sides() {
        let mut m = [true; 400];
        m[8 * 20 + 8] = false;
        let (n, d) = edge_field(&m, 20, 4).unwrap();
        assert_eq!(n, 13);
        assert_eq!(&d[4 * n..4 * n + 10], &[4, 3, 2, 1, 0, 0, 1, 2, 3, 4]);
    }
    #[test]
    fn slope_direction_distinguishes_foot_and_crest() {
        let m: Vec<_> = (0..900).map(|i| i % 30 >= 15).collect();
        for sign in [-1., 1.] {
            let h: Vec<_> = (0..1089).map(|i| sign * (i % 33) as f64 * 10.).collect();
            let (n, f) = foot(&m, 30, &h, &[10.; 29], [1., 0.5, 0.12], [0.05, 0.30]).unwrap();
            assert_eq!(n, 25);
            assert_eq!(f[12], if sign > 0. { 1. } else { 0. });
        }
    }
    #[test]
    fn crest_dives_and_lower_edge_fades() {
        let skin = Skin {
            sag_is_f32: false,
            shelf: 0.014,
            grounded: 0.28,
            dive: 0.3,
            dive_sag: 2.,
            foot_lift: 0.7,
        };
        assert_eq!(skin.vertex(0, 0.9, 0.9, 1., 40., 0.), (1., -2.3));
        assert_eq!(skin.vertex(0, 0.9, 0.9, 1., 40., 1.), (0., 0.));
        assert_eq!(skin.vertex(1, 0.9, 0.9, 1., 0., 1.), (1., 0.7));
    }
    #[test]
    fn offset_bounds() {
        assert_eq!(offset(0.1, 10., 6.), 6.);
        assert_eq!(offset(1., 10., 6.), 0.);
        assert_eq!(coverage(1., 0.014), 0.);
    }
    #[test]
    fn invalid_halos() {
        assert!(edge_field(&[true; 16], 4, 4).is_none());
        assert!(foot(&[true; 25], 5, &[], &[], [1.; 3], [0.; 2]).is_none());
    }
}
