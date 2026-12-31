//! Cells supplying building walls for one road. A cell's position in
//! this result determines the frame in which the walls are measured.
use super::pairwise;
use std::collections::HashSet;

type Point = [f64; 2];
type Cell = (i64, i64);

/// Numeric equivalent of comparing two nonnegative decimals as text.
/// Tile indices are at most ten digits. Right-pad with zeroes, breaking
/// ties by the shorter prefix first (the slash sorts before a digit).
fn decimal(x: i64) -> (i64, i64) {
    (x * 10_i64.pow(9 - x.max(1).ilog10()), x)
}

fn tile_xy(lat: f64, lon: f64, n: f64) -> Point {
    const MAX_LAT: f64 = 85.0511287798066;
    let r = lat.clamp(-MAX_LAT, MAX_LAT).to_radians();
    [
        (lon / 360. + 0.5) * n,
        (0.5 - libm::asinh(libm::tan(r)) / std::f64::consts::TAU) * n,
    ]
}

fn collect(
    samples: impl Iterator<Item = Point>,
    mean: f64,
    dlat: f64,
    z: u32,
) -> Option<Vec<Cell>> {
    let dlon = dlat / libm::cos(mean.to_radians()).max(0.05);
    let n = 1_i64 << z;
    let mut keys = Vec::new();
    let mut seen: Option<HashSet<Cell>> = None;
    let mut last = None;
    for [lon, lat] in samples {
        let [x0, y1] = tile_xy(lat - dlat, lon - dlon, n as f64);
        let [x1, y0] = tile_xy(lat + dlat, lon + dlon, n as f64);
        if ![x0, x1, y0, y1].iter().all(|v| v.is_finite()) {
            return None;
        }
        let (x0, x1) = (x0.floor() as i64, x1.floor() as i64);
        let y0 = (y0.floor() as i64).clamp(0, n - 1);
        let y1 = (y1.floor() as i64).clamp(0, n - 1);
        if x1.saturating_sub(x0) > 64 || y1 - y0 > 64 {
            return None;
        }
        let bounds = (x0, x1, y0, y1);
        if last == Some(bounds) {
            continue;
        }
        last = Some(bounds);
        for x in x0..=x1 {
            let x = x.rem_euclid(n);
            for y in y0..=y1 {
                let key = (x, y);
                // Most roads visit just one or two cells. Use an index
                // only for a longer trip, never for output ordering.
                let fresh = if keys.len() < 16 {
                    !keys.contains(&key)
                } else {
                    seen.get_or_insert_with(|| keys.iter().copied().collect())
                        .insert(key)
                };
                if fresh {
                    keys.push(key);
                }
            }
        }
    }
    keys.sort_unstable_by_key(|&(x, y)| (decimal(x), decimal(y)));
    Some(keys)
}

/// Increasing sample distances permit one forward scan of the arcs per
/// coordinate. Keep the interpolation order and endpoint rules of np_interp.
fn samples<'a>(
    points: &'a [Point],
    arc: &'a [f64],
    count: usize,
    step: f64,
    axis: usize,
) -> impl Iterator<Item = f64> + 'a {
    let end = arc.len() - 1;
    let mut j = 0;
    (0..=count).map(move |i| {
        if i == count {
            return points[end][axis];
        }
        if i == 0 {
            return points[0][axis];
        }
        let x = i as f64 * step;
        if x >= arc[end] {
            return points[end][axis];
        }
        while arc[j + 1] <= x {
            j += 1;
        }
        let (a, b) = (points[j][axis], points[j + 1][axis]);
        let slope = (b - a) / (arc[j + 1] - arc[j]);
        let mut v = slope * (x - arc[j]) + a;
        if v.is_nan() {
            v = slope * (x - arc[j + 1]) + b;
            if v.is_nan() && a == b {
                return a;
            }
        }
        v
    })
}

pub fn near_cells_with(points: &[Point], step: f64, dlat: f64, z: u32) -> Option<Vec<Cell>> {
    let &first = points.first()?;
    if step <= 0. || step.is_nan() || z > 30 || !points.iter().flatten().all(|x| x.is_finite()) {
        return None;
    }
    // Keep the usual short road entirely on the stack until its first
    // result. Preserve the preceding point's latitude for each segment.
    let mut local = [0.; 32];
    let mut heap;
    let arc = if points.len() <= local.len() {
        &mut local[..points.len()]
    } else {
        heap = vec![0.; points.len()];
        heap.as_mut_slice()
    };
    let mut total = 0.;
    for (i, w) in points.windows(2).enumerate() {
        let a = (w[1][1] - w[0][1]) * 111320.;
        let b = (w[1][0] - w[0][0]) * 111320. * libm::cos(w[0][1].to_radians());
        total += libm::hypot(a, b);
        arc[i + 1] = total;
    }
    if !total.is_finite() {
        return None;
    }
    if total == 0. {
        return collect(std::iter::once(first), first[1], dlat, z);
    }
    let count = (total / step).ceil() as usize;
    let last = points[points.len() - 1];
    if count == 0 {
        return collect(std::iter::once(last), last[1], dlat, z);
    }
    if count == 1 {
        return collect(
            [first, last].into_iter(),
            (first[1] + last[1]) / 2.,
            dlat,
            z,
        );
    }
    // The mean latitude fixes the longitudinal padding. Keep just that
    // column and stream longitudes directly into the coverage calculation.
    let mut lat = Vec::new();
    lat.try_reserve_exact(count.checked_add(1)?).ok()?;
    lat.extend(samples(points, arc, count, step, 1));
    let mean = pairwise(&lat) / lat.len() as f64;
    let xy = samples(points, arc, count, step, 0)
        .zip(lat)
        .map(|(x, y)| [x, y]);
    collect(xy, mean, dlat, z)
}
