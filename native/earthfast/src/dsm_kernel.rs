//! Shared by the DEM builder, the development bridge and the world server.

// van Herk / Gil-Werman over one row or a stripe of consecutive columns.
// Finish every prefix and suffix in the stripe before writing back into
// the input. Adjacent columns share cache lines and can be vectorized.
fn stripe<const N: usize, const MAX: bool>(
    data: &mut [f32],
    n: usize,
    stride: usize,
    w: usize,
    prefix: &mut [[f32; N]],
    suffix: &mut [[f32; N]],
) {
    let merge = |a: [f32; N], b: [f32; N]| {
        std::array::from_fn(|i| {
            let wins = if MAX { b[i] > a[i] } else { b[i] < a[i] };
            if wins {
                b[i]
            } else {
                a[i]
            }
        })
    };
    let half = w / 2;
    for (j, entry) in suffix.iter_mut().enumerate() {
        let start = j.saturating_sub(half).min(n - 1) * stride;
        entry.copy_from_slice(&data[start..start + N]);
    }
    for (g, s) in prefix.chunks_exact_mut(w).zip(suffix.chunks_exact_mut(w)) {
        let mut best = s[0];
        g[0] = best;
        for (p, &v) in g[1..].iter_mut().zip(&s[1..]) {
            best = merge(best, v);
            *p = best;
        }
        best = s[w - 1];
        for v in s[..w - 1].iter_mut().rev() {
            best = merge(best, *v);
            *v = best;
        }
    }
    for (i, (&s, &g)) in suffix.iter().zip(&prefix[w - 1..]).take(n).enumerate() {
        data[i * stride..i * stride + N].copy_from_slice(&merge(s, g));
    }
}

// The padding replicates both edges. Running vertically first preserves
// the original selection order, including ties and signed zero.
fn morph<const MAX: bool>(data: &mut [f32], rows: usize, cols: usize, w: usize) {
    if w <= 1 || data.is_empty() {
        return;
    }
    let padded = |n: usize| (n + 2 * (w / 2)).div_ceil(w) * w;
    const LANES: usize = 16;
    let end = cols / LANES * LANES;
    if end != 0 {
        let mut g = vec![[0.; LANES]; padded(rows)];
        let mut s = vec![[0.; LANES]; g.len()];
        for j in (0..end).step_by(LANES) {
            stripe::<LANES, MAX>(&mut data[j..], rows, cols, w, &mut g, &mut s);
        }
    }
    let mut g = vec![[0.]; padded(cols.max(rows))];
    let mut s = vec![[0.]; g.len()];
    for j in end..cols {
        stripe::<1, MAX>(
            &mut data[j..],
            rows,
            cols,
            w,
            &mut g[..padded(rows)],
            &mut s[..padded(rows)],
        );
    }
    for row in data.chunks_exact_mut(cols) {
        stripe::<1, MAX>(
            row,
            cols,
            1,
            w,
            &mut g[..padded(cols)],
            &mut s[..padded(cols)],
        );
    }
}

fn opening(a: &[f32], rows: usize, cols: usize, w: usize) -> Vec<f32> {
    let mut pixels = a.to_vec();
    morph::<false>(&mut pixels, rows, cols, w);
    morph::<true>(&mut pixels, rows, cols, w);
    pixels
}

// Preserve NumPy's accumulation order (columns, then rows, both f64).
// After each row only the last w+1 integral rows can still be referenced.
fn box_mean(a: &[f32], rows: usize, cols: usize, w: usize) -> Vec<f32> {
    if w <= 1 || a.is_empty() {
        return a.to_vec();
    }
    let h = w / 2;
    let (pr, pc) = (rows + 2 * h, cols + 2 * h);
    let mut columns = vec![0f64; pc];
    let mut sums = vec![0f64; (w + 1) * (pc + 1)];
    let area = (w * w) as f64;
    let mut out = vec![0f32; rows * cols];
    for i in 0..pr {
        let base = i.saturating_sub(h).min(rows - 1) * cols;
        let bottom = (i + 1) % (w + 1) * (pc + 1);
        let mut acc = 0.;
        for (j, sum) in columns.iter_mut().enumerate() {
            *sum += f64::from(a[base + j.saturating_sub(h).min(cols - 1)]);
            acc += *sum;
            sums[bottom + j + 1] = acc;
        }
        if i + 1 >= w && i + 1 - w < rows {
            let y = i + 1 - w;
            let top = y % (w + 1) * (pc + 1);
            for j in 0..cols {
                let s = sums[bottom + j + w] - sums[top + j + w] - sums[bottom + j] + sums[top + j];
                out[y * cols + j] = (s / area) as f32;
            }
        }
    }
    out
}

#[allow(clippy::too_many_arguments)]
pub(super) fn apply(
    src: &[f32],
    rows: usize,
    cols: usize,
    px_m: impl Fn(usize) -> f32,
    window_m: f32,
    threshold_m: f32,
    slope_k: f32,
    max_cut_m: f32,
    w: usize,
    w_half: usize,
    wr: usize,
    w_small: usize,
    hills_m: f32,
    flat_m: f32,
    cut_lo: f32,
    cut_hi: f32,
) -> Vec<f32> {
    let mut cut = opening(src, rows, cols, w);
    let mean = box_mean(&cut, rows, cols, w_half);
    for (v, &original) in cut.iter_mut().zip(src) {
        *v = original - *v;
    }
    // Reuse the two relief grids for the output and the local deepest cut.
    let mut out = opening(src, rows, cols, w_small);
    let mut deep = out.clone();
    morph::<true>(&mut out, rows, cols, wr);
    morph::<false>(&mut deep, rows, cols, wr);
    for (high, &low) in out.iter_mut().zip(&deep) {
        *high -= low;
    }
    deep.copy_from_slice(&cut);
    morph::<true>(&mut deep, rows, cols, w);
    let half = window_m / 2.;
    let soft = if threshold_m > 0.5 { threshold_m } else { 0.5 };
    // Consume central differences immediately. Edge cells use a one-sided
    // difference. The builder passes a different metric scale per row.
    for i in 0..rows {
        let dx = px_m(i);
        let two = 2. * dx;
        for j in 0..cols {
            let k = i * cols + j;
            let gy = if rows < 2 {
                0.
            } else if i == 0 {
                (mean[k + cols] - mean[k]) / dx
            } else if i == rows - 1 {
                (mean[k] - mean[k - cols]) / dx
            } else {
                (mean[k + cols] - mean[k - cols]) / two
            };
            let gx = if cols < 2 {
                0.
            } else if j == 0 {
                (mean[k + 1] - mean[k]) / dx
            } else if j == cols - 1 {
                (mean[k] - mean[k - 1]) / dx
            } else {
                (mean[k + 1] - mean[k - 1]) / two
            };
            let rise = libm::hypotf(gx, gy) * half;
            let thr = threshold_m + slope_k * rise;
            let mut kk = ((cut[k] - thr) / soft).clamp(0., 1.);
            kk *= ((hills_m - out[k]) / (hills_m - flat_m)).clamp(0., 1.);
            kk *= ((cut_hi - deep[k]) / (cut_hi - cut_lo)).clamp(0., 1.);
            let c = cut[k] * kk;
            out[k] = src[k] - if c < max_cut_m { c } else { max_cut_m };
        }
    }
    out
}
