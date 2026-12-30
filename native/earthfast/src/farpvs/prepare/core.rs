//! CPU preparation for potential visibility. The DEM and packed visibility
//! inputs are borrowed. No arrays of per-cell coordinates or f64 slopes.
#[path = "rays.rs"]
pub mod rays;

fn combine<const HIGH: bool>(a: f32, b: f32) -> f32 {
    // numpy minimum/maximum: propagate NaNs, keep b on a tie (signed zeros).
    if a.is_nan() || if HIGH { a > b } else { a < b } {
        a
    } else {
        b
    }
}

/// Separable 3x3 pooling. One row holds the vertical pass. Do not clamp
/// missing neighbours: reintroducing the center can change a signed zero.
fn spread<const HIGH: bool>(a: &[f32], n: usize) -> Vec<f32> {
    let mut out = vec![0.; a.len()];
    let mut row = vec![0.; n];
    for j in 0..n {
        let start = j * n;
        row.copy_from_slice(&a[start..start + n]);
        if j > 0 {
            for (x, &y) in row.iter_mut().zip(&a[start - n..start]) {
                *x = combine::<HIGH>(*x, y);
            }
        }
        if j + 1 < n {
            for (x, &y) in row.iter_mut().zip(&a[start + n..start + 2 * n]) {
                *x = combine::<HIGH>(*x, y);
            }
        }
        let dst = &mut out[start..start + n];
        dst.copy_from_slice(&row);
        for (x, &y) in dst[1..].iter_mut().zip(&row) {
            *x = combine::<HIGH>(*x, y);
        }
        for (x, &y) in dst.iter_mut().zip(&row[1..]) {
            *x = combine::<HIGH>(*x, y);
        }
    }
    out
}

pub struct Slopes {
    pub relief: bool,
    pub safety: f32,
    pub floor: f32,
    pub cap: f32,
}

pub fn raster(
    a: &[f32],
    n: usize,
    cell: f64,
    pad: f32,
    slope: Slopes,
    hypot: impl Fn(f64, f64) -> f64,
) -> (Vec<f32>, Vec<f32>, Vec<f32>) {
    let lo = spread::<false>(a, n);
    let mut hi = spread::<true>(a, n);
    let mut gradient = vec![0.; a.len()];
    let span = (2. * cell) as f32;
    let width = (3. * cell) as f32;
    for j in 0..n {
        for i in 0..n {
            let k = j * n + i;
            hi[k] += pad;
            let mut g = if i > 0 && i + 1 < n {
                (a[k + 1] - a[k - 1]).abs() / span
            } else {
                0.
            };
            if j > 0 && j + 1 < n {
                let gy = (a[k + n] - a[k - n]).abs() / span;
                // dnp.hypot widens its f32 arguments, then rounds once.
                g = hypot(g as f64, gy as f64) as f32;
            }
            if slope.relief {
                g = combine::<true>(g, (hi[k] - lo[k] - pad) / width);
            }
            gradient[k] = g;
        }
    }
    let mut sl = spread::<true>(&gradient, n);
    for v in &mut sl {
        *v = combine::<false>(*v * slope.safety + slope.floor, slope.cap);
    }
    (lo, hi, sl)
}

pub struct Ring<'a> {
    pub lo: &'a [f32],
    pub hi: &'a [f32],
    pub n: usize,
    pub x0: f64,
    pub y0: f64,
    pub cell: f64,
}

pub fn ground(rings: &[Ring<'_>], x: f64, y: f64) -> Option<(f64, f64)> {
    for r in rings {
        let i = ((x - r.x0) / r.cell).floor();
        let j = ((y - r.y0) / r.cell).floor();
        if i >= 0. && j >= 0. && i < r.n as f64 && j < r.n as f64 {
            let k = j as usize * r.n + i as usize;
            return Some((r.lo[k] as f64, r.hi[k] as f64));
        }
    }
    None
}

/// Walk in meshgrid order. The first closest point is compulsory, even when
/// its cell lies off the DEM. Keep its insertion point to preserve LRU order.
pub fn reachable(
    rings: &[Ring<'_>],
    (cx, cy, half): (f64, f64, f64),
    (px, py, base): (f64, f64, f64),
    (step, grade, slack): (f64, f64, f64),
    hypot: impl Fn(f64, f64) -> f64,
) -> Option<Vec<(i64, i64)>> {
    let n = (half / step).round_ties_even() as i64;
    let x0 = (cx / step).round_ties_even() as i64;
    let y0 = (cy / step).round_ties_even() as i64;
    let side = usize::try_from(n).ok()?.checked_mul(2)?.checked_add(1)?;
    let mut keys = Vec::new();
    keys.try_reserve_exact(side.checked_mul(side)?).ok()?;
    let mut nearest: Option<(f64, usize, (i64, i64), bool)> = None;
    for j in y0.checked_sub(n)?..=y0.checked_add(n)? {
        let y = j as f64 * step;
        for i in x0.checked_sub(n)?..=x0.checked_add(n)? {
            let x = i as f64 * step;
            let d = hypot(x - px, y - py);
            let reach = grade * d + slack;
            let ok = ground(rings, x, y)
                .is_some_and(|(lo, hi)| lo.is_finite() && lo - reach <= base && hi + reach >= base);
            if nearest.is_none_or(|(best, ..)| d < best) {
                nearest = Some((d, keys.len(), (i, j), ok));
            }
            if ok {
                keys.push((i, j));
            }
        }
    }
    if let Some((_, index, key, false)) = nearest {
        keys.insert(index, key);
    }
    Some(keys)
}

/// Union packed big-endian rows into one bitmap per ring, then compute the
/// inclusive area table directly, without unpacked arrays or i64 cumsums.
pub fn area_tables(views: &[Vec<&[u8]>], shapes: &[(usize, usize)]) -> Option<Vec<Vec<i32>>> {
    if views.is_empty() {
        return Some(Vec::new());
    }
    let mut out = Vec::with_capacity(shapes.len());
    for (r, &(height, width)) in shapes.iter().enumerate() {
        let len = height.checked_mul(width)?.div_ceil(8);
        let mut mask = views[0].get(r)?.get(..len)?.to_vec();
        for view in &views[1..] {
            let bytes = view.get(r)?.get(..len)?;
            for (a, b) in mask.iter_mut().zip(bytes) {
                *a |= b;
            }
        }
        let stride = width.checked_add(1)?;
        let mut sat = vec![0_i32; height.checked_add(1)?.checked_mul(stride)?];
        for j in 0..height {
            let mut row = 0_i32;
            for i in 0..width {
                let bit = j * width + i;
                row += i32::from((mask[bit / 8] >> (7 - bit % 8)) & 1);
                let above = j * stride + i + 1;
                sat[above + stride] = sat[above].wrapping_add(row);
            }
        }
        out.push(sat);
    }
    Some(out)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn pool_borders_and_slopes() {
        let a = [0., 0., 0., 0., 0., 1., 0., 0., 0.];
        let (lo, hi, sl) = raster(
            &a,
            3,
            1.,
            5.,
            Slopes {
                relief: true,
                safety: 1.,
                floor: 0.,
                cap: 2.,
            },
            |a, b| (a * a + b * b).sqrt(),
        );
        assert_eq!(lo, [0.; 9]);
        assert_eq!(hi, [5., 6., 6., 5., 6., 6., 5., 6., 6.]);
        assert_eq!(sl, [0.5; 9]);
    }
    #[test]
    fn compulsory_nearest_keeps_first_tie() {
        let keys = reachable(&[], (0., 0., 1.), (0.5, 0.5, 0.), (1., 0., 0.), |x, y| {
            x * x + y * y
        })
        .unwrap();
        assert_eq!(keys, [(0, 0)]);
    }
    #[test]
    fn area_rows_share_a_byte_and_ignore_the_padding() {
        let a: &[u8] = &[0b10000111];
        let b: &[u8] = &[0b00100011];
        let sat = area_tables(&[vec![a], vec![b]], &[(2, 3)]).unwrap();
        assert_eq!(sat[0], [0, 0, 0, 0, 0, 1, 1, 2, 0, 1, 1, 3]);
        assert!(area_tables(&[vec![a]], &[(3, 3)]).is_none());
    }
}
