//! Geometry inputs for road specifications. Keep the original summation order
//! and libm operations to agree at width and roundabout thresholds.
use super::linear;

/// This is the full contiguous coordinate span, including gaps between parts.
pub(crate) fn length(n: usize, point: impl Fn(usize) -> [f64; 2]) -> f64 {
    if n < 2 {
        return f64::NAN;
    }
    let mut prev = point(0);
    let cos = libm::cos(prev[1].to_radians());
    let mut length = 0.;
    for i in 1..n {
        let p = point(i);
        let dx = (p[0] - prev[0]) * 111320. * cos;
        let dy = (p[1] - prev[1]) * 111320.;
        length += libm::hypot(dx, dy);
        prev = p;
    }
    length
}

/// NumPy's eight accumulators and 128-value block boundary, directly from
/// longitude/latitude pairs without materializing the latitude column.
fn lat_sum(start: usize, n: usize, point: &impl Fn(usize) -> [f64; 2]) -> f64 {
    if n > 128 {
        let half = (n / 2) & !7;
        return lat_sum(start, half, point) + lat_sum(start + half, n - half, point);
    }
    let mut sum = 0.;
    let mut p = start;
    if n >= 8 {
        let mut v: [f64; 8] = std::array::from_fn(|j| point(p + j)[1]);
        p += 8;
        while p + 8 <= start + n {
            for (j, x) in v.iter_mut().enumerate() {
                *x += point(p + j)[1];
            }
            p += 8;
        }
        sum = ((v[0] + v[1]) + (v[2] + v[3])) + ((v[4] + v[5]) + (v[6] + v[7]));
    }
    (p..start + n).fold(sum, |s, i| s + point(i)[1])
}

fn equation([x, y]: [f64; 2]) -> ([f64; 3], f64) {
    ([2. * x, 2. * y, 1.], x * x + y * y)
}

/// On a rank-deficient fit, reconstruct the unscaled normal equations only
/// here. Most rings use QR and never need the unscaled rows again.
fn minimum_norm(n: usize, xy: &impl Fn(usize) -> [f64; 2]) -> [f64; 3] {
    let (row, rhs) = equation(xy(0));
    let mut ata = vec![0.; 9];
    for (chunk, x) in ata.as_chunks_mut::<3>().0.iter_mut().zip(row) {
        chunk.copy_from_slice(&row.map(|y| x * y));
    }
    let mut atb = row.map(|x| x * rhs);
    for i in 1..n {
        let (row, rhs) = equation(xy(i));
        for (j, x) in row.iter().enumerate() {
            atb[j] += x * rhs;
            for k in 0..3 {
                ata[3 * j + k] += x * row[k];
            }
        }
    }
    let (w, v) = linear::sym_eig(ata, 3);
    let inv = std::array::from_fn::<_, 3, _>(|i| if w[i] > 1e-12 * w[2] { 1. / w[i] } else { 0. });
    let t =
        std::array::from_fn::<_, 3, _>(|i| v[i] * atb[0] + v[3 + i] * atb[1] + v[6 + i] * atb[2]);
    std::array::from_fn(|i| {
        let j = 3 * i;
        (v[j] * inv[0]) * t[0] + (v[j + 1] * inv[1]) * t[1] + (v[j + 2] * inv[2]) * t[2]
    })
}

fn fit(n: usize, xy: &impl Fn(usize) -> [f64; 2]) -> [f64; 3] {
    let mut a = Vec::with_capacity(n * 3);
    let mut b = Vec::with_capacity(n);
    let mut norms = [0.0; 3];
    for i in 0..n {
        let (row, rhs) = equation(xy(i));
        for j in 0..3 {
            norms[j] += row[j] * row[j];
        }
        a.extend(row);
        b.push(rhs);
    }
    let scale = norms.map(|x: f64| if x > 0.0 { x.sqrt() } else { 1.0 });
    for row in a.as_chunks_mut::<3>().0 {
        for j in 0..3 {
            row[j] /= scale[j];
        }
    }
    match linear::lstsq(a, n, 3, b, 1, 1e-10) {
        Some(x) => std::array::from_fn(|j| x[j] / scale[j]),
        None => minimum_norm(n, xy),
    }
}

/// Least-squares circle for the first ring. Use 110540 m per latitude
/// degree here, distinct from the length calculation's scale.
pub(crate) fn radius(n: usize, point: impl Fn(usize) -> [f64; 2]) -> Option<f64> {
    if n < 5 {
        return None;
    }
    let mean = lat_sum(0, n, &point) / n as f64;
    let k = libm::cos(mean.to_radians()) * 111320.;
    let [lon, lat] = point(0);
    let xy = |i| {
        let p = point(i);
        [(p[0] - lon) * k, (p[1] - lat) * 110540.]
    };
    let [cx, cy, c] = fit(n, &xy);
    let r = (c + cx * cx + cy * cy).sqrt();
    if !(3.0..=80.0).contains(&r) {
        return None;
    }
    (0..n)
        .all(|i| {
            let [x, y] = xy(i);
            (libm::hypot(x - cx, y - cy) - r).abs() <= 0.15 * r
        })
        .then_some(r)
}
