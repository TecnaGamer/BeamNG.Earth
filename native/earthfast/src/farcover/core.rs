//! Clearance between a far mesh and the block below it, or between
//! successive far meshes. Heights and all intermediate arithmetic are f64.

pub type Bounds = (f64, f64, f64, f64);

/// Match farfield.lua's partial tiles. Fully contained tiles are hidden or
/// already underneath the block, so they don't need an exact sink.
pub fn partial((x0, y0, x1, y1): Bounds, (w, s, e, n): Bounds) -> bool {
    const EPS: f64 = 0.01;
    x0 < e - EPS
        && w + EPS < x1
        && y0 < n - EPS
        && s + EPS < y1
        && !(x0 >= w - EPS && y0 >= s - EPS && x1 <= e + EPS && y1 <= n + EPS)
}

pub struct Tile<'a> {
    bounds: Bounds,
    grid: &'a [f64],
    n: usize,
    step: f64,
}

impl<'a> Tile<'a> {
    pub fn new(bounds: Bounds, grid: &'a [f64], n: usize, size: f64) -> Option<Self> {
        if n < 2 || n.checked_mul(n)? != grid.len() {
            return None;
        }
        let step = size / (n - 1) as f64;
        (step > 0. && step.is_finite()).then_some(Self {
            bounds,
            grid,
            n,
            step,
        })
    }
}

fn overlap(lo: f64, hi: f64, origin: f64, square: f64, len: usize) -> Option<(usize, usize)> {
    let start = ((lo - origin) / square - 1e-9).ceil().max(0.);
    let end = ((hi - origin) / square + 1e-9).floor().min(len as f64 - 1.);
    (start <= end).then_some((start as usize, end as usize))
}

fn cell(u: f64, n: usize) -> (usize, f64) {
    let i = (u.floor() as usize).min(n - 2);
    (i, u - i as f64)
}

/// Stream only the samples under the tile. Cache the horizontal products
/// for the current mesh strip, retaining the original order of operations:
/// reassociation can change the centimetre the mod receives.
pub fn sink(
    tile: &Tile<'_>,
    (bx, by): (f64, f64),
    square: f64,
    len: usize,
    margin: f64,
    height: impl Fn(usize, usize) -> f64,
) -> Option<f64> {
    let (x0, y0, x1, y1) = tile.bounds;
    let (west, east) = overlap(x0, x1, bx, square, len)?;
    let (south, north) = overlap(y0, y1, by, square, len)?;
    let (g, n) = (tile.grid, tile.n);
    let cols: Vec<_> = (west..=east)
        .map(|x| cell((bx + x as f64 * square - x0) / tile.step, n))
        .collect();
    let mut strip = Vec::with_capacity(cols.len());
    let mut current = None;
    let mut worst = 0.0_f64;
    // A NaN in the old 128-row maximum discarded that entire chunk.
    for first in (south..=north).step_by(128) {
        let mut chunk = 0.0_f64;
        'rows: for y in first..=north.min(first + 127) {
            let (j, v) = cell((by + y as f64 * square - y0) / tile.step, n);
            if current != Some(j) {
                current = Some(j);
                strip.clear();
                for &(i, u) in &cols {
                    let k = j * n + i;
                    let (a, b, c, d) = (g[k], g[k + 1], g[k + n], g[k + n + 1]);
                    let diagonal = (a - b - c + d).abs() * 0.25;
                    strip.push((a * (1. - u), b * u, c * (1. - u), d * u, diagonal));
                }
            }
            for (x, &(a, b, c, d, diagonal)) in strip.iter().enumerate() {
                let top = a * (1. - v) + b * (1. - v) + c * v + d * v + diagonal;
                let dz = top - height(y, west + x);
                if dz.is_nan() {
                    chunk = 0.;
                    break 'rows;
                }
                chunk = chunk.max(dz);
            }
        }
        worst = worst.max(chunk);
    }
    Some(worst + margin)
}

pub fn round_up(sink: f64) -> Option<f64> {
    let cm = (sink * 100.).ceil();
    cm.is_finite().then_some(cm / 100.)
}

/// Compare on the group's finest lattice, including the final row and
/// column. Two aligned quadtree tiles overlap on the smaller tile. Reuse
/// the renderer's alternating-diagonal interpolation for both surfaces.
pub fn deltas(
    adds: &[Tile<'_>],
    removes: &[Tile<'_>],
    surface: impl Fn(&[f64], usize, f64, f64) -> f64,
) -> Option<(f64, f64)> {
    let sp = adds
        .iter()
        .chain(removes)
        .map(|t| t.step)
        .fold(f64::INFINITY, f64::min);
    let at = |t: &Tile<'_>, x: f64, y: f64| {
        surface(
            t.grid,
            t.n,
            (x - t.bounds.0) / t.step,
            (y - t.bounds.1) / t.step,
        )
    };
    let (mut up, mut down) = (0.0_f64, 0.0_f64);
    for a in adds {
        let (ax, ay, ae, an) = a.bounds;
        'pair: for b in removes {
            let (bx, by, be, bn) = b.bounds;
            let (x0, y0, x1, y1) = (ax.max(bx), ay.max(by), ae.min(be), an.min(bn));
            if x0 >= x1 || y0 >= y1 {
                continue;
            }
            let nx = ((x1 - x0) / sp).round_ties_even() as usize;
            let ny = ((y1 - y0) / sp).round_ties_even() as usize;
            nx.checked_add(1)?.checked_mul(ny.checked_add(1)?)?;
            let (mut hi, mut lo) = (0.0_f64, 0.0_f64);
            for j in 0..=ny {
                let y = y0 + j as f64 * sp;
                for i in 0..=nx {
                    let x = x0 + i as f64 * sp;
                    let dz = at(a, x, y) - at(b, x, y);
                    if dz.is_nan() {
                        continue 'pair;
                    }
                    hi = hi.max(dz);
                    lo = lo.max(-dz);
                }
            }
            up = up.max(hi);
            down = down.max(lo);
        }
    }
    Some((up, down))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn partial_requires_overlap_and_a_protruding_edge() {
        let block = (0., 0., 10., 10.);
        assert!(!partial((-0.01, 1., 5., 6.), block));
        assert!(partial((-0.02, 1., 5., 6.), block));
        assert!(!partial((9.99, 1., 15., 6.), block));
    }

    #[test]
    fn diagonal_and_northeast_boundary() {
        let tile = Tile::new((0., 0., 2., 2.), &[0., 0., 0., 4.], 2, 2.).unwrap();
        let sample = |xy| sink(&tile, xy, 1., 1, 0.5, |_, _| 0.);
        assert_eq!(sample((1., 1.)), Some(2.5));
        assert_eq!(sample((2., 2.)), Some(5.5));
        assert_eq!(sample((-1., 0.)), None);
        assert_eq!(sample((0., 3.)), None);
        assert_eq!(round_up(2.501), Some(2.51));
        assert_eq!(round_up(f64::INFINITY), None);
    }

    #[test]
    fn nan_discards_only_its_chunk() {
        let tile = Tile::new((0., 0., 128., 128.), &[0.; 4], 2, 128.).unwrap();
        let h = |y, _| match y {
            1 => f64::NAN,
            128 => -1.,
            _ => -10.,
        };
        assert_eq!(sink(&tile, (0., 0.), 1., 129, 0.5, h), Some(1.5));
    }

    #[test]
    fn finest_spacing_includes_both_corners() {
        let a = Tile::new((-2., -2., 0., 0.), &[0.; 4], 2, 2.).unwrap();
        let b = Tile::new((-1., -2., 0., -1.), &[0.; 9], 3, 1.).unwrap();
        let sample = |_: &[f64], n, x, y| if n == 2 { 2. * x } else { y };
        assert_eq!(deltas(&[a], &[b], sample), Some((2., 1.)));
        assert_eq!(deltas(&[], &[], sample), Some((0., 0.)));
    }
}
