//! Closed-ring geometry and WKB for Overture and the BNWT builder.
//! All kernels are independent of NumPy, DuckDB and the interpreter.
use std::ops::{Add, Div, Mul, Neg, Sub};

pub type Ring = Vec<[f64; 2]>;
pub type Parts = Vec<Vec<Ring>>;
pub type Geometry = (u8, Parts);

#[derive(Debug, PartialEq)]
pub enum WkbError {
    Truncated,
    Count(usize),
    Unsupported(u32),
    Dimension(u32),
}

struct Wkb<'a> {
    bytes: &'a [u8],
    off: usize,
}

impl Wkb<'_> {
    fn count(&mut self, little: bool) -> Result<u32, WkbError> {
        let p = self.off;
        let data = self.bytes.get(p..p + 4).ok_or(WkbError::Count(p))?;
        self.off += 4;
        let b = [data[0], data[1], data[2], data[3]];
        Ok(if little {
            u32::from_le_bytes(b)
        } else {
            u32::from_be_bytes(b)
        })
    }

    fn coords(&mut self, little: bool, dims: usize, n: u32) -> Result<Ring, WkbError> {
        let stride = dims * 8;
        let end = (n as usize)
            .checked_mul(stride)
            .and_then(|bytes| self.off.checked_add(bytes))
            .ok_or(WkbError::Truncated)?;
        let raw = self.bytes.get(self.off..end).ok_or(WkbError::Truncated)?;
        self.off = end;
        // Only after checking the entire payload can the declared count
        // be used as an allocation size. Ignore the optional Z/M ordinates.
        Ok(raw
            .chunks_exact(stride)
            .map(|p| {
                let mut x = [0u8; 8];
                let mut y = [0u8; 8];
                x.copy_from_slice(&p[..8]);
                y.copy_from_slice(&p[8..16]);
                if little {
                    [f64::from_le_bytes(x), f64::from_le_bytes(y)]
                } else {
                    [f64::from_be_bytes(x), f64::from_be_bytes(y)]
                }
            })
            .collect())
    }
}

struct Collection {
    tag: u32,
    remaining: u32,
    kinds: Vec<u8>,
    parts: Parts,
}

impl Collection {
    fn finish(self) -> Geometry {
        if self.tag != 7 {
            return ((self.tag - 3) as u8, self.parts);
        }
        let kind = self.kinds.iter().copied().max().unwrap_or(1);
        // Archive compatibility: a GeometryCollection paired the direct
        // child kinds with the flattened parts in order (including multis).
        let parts = self
            .kinds
            .into_iter()
            .zip(self.parts)
            .filter_map(|(k, p)| (k == kind).then_some(p))
            .collect();
        (kind, parts)
    }
}

/// Iterative so nested collections never consume the process call stack.
pub fn parse(bytes: &[u8]) -> Result<Geometry, WkbError> {
    let mut src = Wkb { bytes, off: 0 };
    let mut parents: Vec<Collection> = Vec::new();
    loop {
        if src.off + 5 > bytes.len() {
            return Err(WkbError::Truncated);
        }
        let little = bytes[src.off] == 1;
        src.off += 1;
        let raw = src.count(little)?;
        let mut dims = 2 + (raw >> 30).count_ones() as usize;
        if raw & 0x20000000 != 0 {
            src.off += 4;
        }
        let mut tag = raw & 0x0fffffff;
        if tag >= 1000 {
            dims = match tag / 1000 {
                1 | 2 => 3,
                3 => 4,
                n => return Err(WkbError::Dimension(n)),
            };
            tag %= 1000;
        }
        let mut geom = match tag {
            1 => (1, vec![vec![src.coords(little, dims, 1)?]]),
            2 => {
                let n = src.count(little)?;
                (2, vec![vec![src.coords(little, dims, n)?]])
            }
            3 => {
                let n = src.count(little)?;
                let mut rings = Vec::new();
                for _ in 0..n {
                    let k = src.count(little)?;
                    rings.push(src.coords(little, dims, k)?);
                }
                (3, vec![rings])
            }
            4..=7 => {
                let remaining = src.count(little)?;
                let group = Collection {
                    tag,
                    remaining,
                    kinds: Vec::new(),
                    parts: Vec::new(),
                };
                if remaining > 0 {
                    parents.push(group);
                    continue;
                }
                group.finish()
            }
            other => return Err(WkbError::Unsupported(other)),
        };
        loop {
            let Some(parent) = parents.last_mut() else {
                return Ok(geom);
            };
            if parent.tag == 7 {
                parent.kinds.push(geom.0);
            }
            if parent.parts.is_empty() {
                parent.parts = geom.1;
            } else {
                parent.parts.extend(geom.1);
            }
            parent.remaining -= 1;
            if parent.remaining > 0 {
                break;
            }
            // The just-completed parent becomes the next outer child.
            if let Some(group) = parents.pop() {
                geom = group.finish();
            } else {
                return Err(WkbError::Truncated);
            }
        }
    }
}

pub trait Coord:
    Copy
    + PartialOrd
    + Into<f64>
    + Add<Output = Self>
    + Sub<Output = Self>
    + Mul<Output = Self>
    + Div<Output = Self>
    + Neg<Output = Self>
{
}
impl Coord for f32 {}
impl Coord for f64 {}

#[derive(Debug, PartialEq)]
pub enum AreaError {
    Overflow,
    OppositeInfinities,
}

/// Test the exact sum of the rounded cross-products, in the same order
/// as math.fsum. Nonoverlapping partials represent zero iff none remain.
/// Summing (x*y' - y*x') per edge instead would round away tiny polygons.
fn zero_area<T: Coord>(points: &[T], dim: usize) -> Result<bool, AreaError> {
    let mut partials: Vec<f64> = Vec::new();
    let mut pos_inf = false;
    let mut neg_inf = false;
    let mut nan = false;
    for axis in 0..=1 {
        for i in (0..points.len()).step_by(dim) {
            let j = if i + dim == points.len() { 0 } else { i + dim };
            let product = points[i + axis] * points[j + 1 - axis];
            let mut x: f64 = if axis == 0 { product } else { -product }.into();
            if !x.is_finite() {
                pos_inf |= x == f64::INFINITY;
                neg_inf |= x == f64::NEG_INFINITY;
                nan |= x.is_nan();
                partials.clear();
                continue;
            }
            let mut kept = 0;
            for k in 0..partials.len() {
                let mut y = partials[k];
                if x.abs() < y.abs() {
                    std::mem::swap(&mut x, &mut y);
                }
                let hi = x + y;
                let lo = y - (hi - x);
                if lo != 0. {
                    partials[kept] = lo;
                    kept += 1;
                }
                x = hi;
            }
            partials.truncate(kept);
            if !x.is_finite() {
                return Err(AreaError::Overflow);
            }
            if x != 0. {
                partials.push(x);
            }
        }
    }
    if pos_inf && neg_inf {
        return Err(AreaError::OppositeInfinities);
    }
    Ok(partials.is_empty() && !pos_inf && !neg_inf && !nan)
}

pub fn inside<T: Coord>(points: &[T], dim: usize, [x0, y0, x1, y1]: [T; 4]) -> bool {
    points
        .chunks_exact(dim)
        .all(|p| p[0] >= x0 && p[0] <= x1 && p[1] >= y0 && p[1] <= y1)
}

fn open<T: Coord>(points: &[T], dim: usize) -> Option<Vec<T>> {
    if dim < 2 || points.len() / dim < 3 {
        return None;
    }
    let mut p = points.to_vec();
    if p[..dim] == p[p.len() - dim..] {
        p.truncate(p.len() - dim);
    }
    Some(p)
}

// Sutherland-Hodgman in the source edge order. Interpolate every
// ordinate (the road paint path includes height) and snap the cut axis.
// A promoted edge still takes its point differences in the input dtype.
fn cut<S: Coord, T: Coord + From<S>>(
    p: &[S],
    dim: usize,
    bound: usize,
    edge: T,
    dst: &mut Vec<T>,
) -> bool {
    let axis = bound % 2;
    let keep = |v: S| {
        if bound < 2 {
            T::from(v) >= edge
        } else {
            T::from(v) <= edge
        }
    };
    if p.chunks_exact(dim).all(|point| keep(point[axis])) {
        return false;
    }
    dst.clear();
    for i in (0..p.len()).step_by(dim) {
        let j = if i + dim == p.len() { 0 } else { i + dim };
        let a = &p[i..i + dim];
        let b = &p[j..j + dim];
        let end = keep(b[axis]);
        if keep(a[axis]) != end {
            let d = T::from(b[axis] - a[axis]);
            let delta = edge - T::from(a[axis]);
            let t = if d.into() == 0. { delta } else { delta / d };
            for k in 0..dim {
                dst.push(if k == axis {
                    edge
                } else {
                    T::from(a[k]) + t * T::from(b[k] - a[k])
                });
            }
        }
        if end {
            dst.extend(b.iter().copied().map(T::from));
        }
    }
    true
}

fn close<T: Coord>(mut p: Vec<T>, dim: usize) -> Result<Option<Vec<T>>, AreaError> {
    // Consecutive duplicate vertices on the box edges, then a repeated end.
    let mut k = 0;
    for i in (0..p.len()).step_by(dim) {
        if k == 0 || p[i..i + dim] != p[k - dim..k] {
            p.copy_within(i..i + dim, k);
            k += dim;
        }
    }
    if k > dim && p[..dim] == p[k - dim..k] {
        k -= dim;
    }
    p.truncate(k);
    if k / dim < 3 || zero_area(&p, dim)? {
        return Ok(None);
    }
    p.extend_from_within(..dim);
    Ok(Some(p))
}

const EDGES: [usize; 4] = [0, 2, 1, 3];

fn edges(
    mut p: Vec<f64>,
    dim: usize,
    bounds: [f64; 4],
    remaining: &[usize],
) -> Result<Option<(Vec<f64>, bool)>, AreaError> {
    let mut scratch = Vec::new();
    let mut crossed = false;
    for &i in remaining {
        if p.len() / dim < 3 {
            return Ok(None);
        }
        if cut(&p, dim, i, bounds[i], &mut scratch) {
            std::mem::swap(&mut p, &mut scratch);
            crossed = true;
        }
    }
    Ok(close(p, dim)?.map(|v| (v, crossed)))
}

pub fn clip(
    points: &[f64],
    dim: usize,
    bounds: [f64; 4],
) -> Result<Option<(Vec<f64>, bool)>, AreaError> {
    let Some(p) = open(points, dim) else {
        return Ok(None);
    };
    edges(p, dim, bounds, &EDGES)
}

pub enum Precision {
    Single(Vec<f32>),
    Double(Vec<f64>),
}

/// NumPy promotes a float32 ring only upon crossing a float64 bound,
/// so even the first promoted intersection depends on the source dtype.
pub fn clip32(
    points: &[f32],
    dim: usize,
    bounds: [f64; 4],
    wide: [bool; 4],
) -> Result<Option<Precision>, AreaError> {
    let Some(mut p) = open(points, dim) else {
        return Ok(None);
    };
    let mut scratch = Vec::new();
    for (pos, &i) in EDGES.iter().enumerate() {
        if p.len() / dim < 3 {
            return Ok(None);
        }
        if wide[i] {
            let mut promoted = Vec::new();
            if cut(&p, dim, i, bounds[i], &mut promoted) {
                return Ok(edges(promoted, dim, bounds, &EDGES[pos + 1..])?
                    .map(|(data, _)| Precision::Double(data)));
            }
        } else if cut(&p, dim, i, bounds[i] as f32, &mut scratch) {
            std::mem::swap(&mut p, &mut scratch);
        }
    }
    Ok(close(p, dim)?.map(Precision::Single))
}

/// Return None when the original array must be kept, including short rings.
pub fn simplify(p: &[f64], dim: usize, tol: f64) -> Option<Vec<f64>> {
    let n = p.len().checked_div(dim)?;
    if n <= 4 {
        return None;
    }
    let point = |i: usize| &p[i * dim..(i + 1) * dim];
    let mut far = 0;
    let mut largest = -1.;
    for i in 0..n {
        let mut d = 0.;
        for k in 0..dim {
            let v = point(i)[k] - p[k];
            d += v * v;
        }
        if d > largest || d.is_nan() {
            far = i;
            largest = d;
        }
        if d.is_nan() {
            break;
        }
    }
    let mut keep = vec![false; n];
    keep[0] = true;
    keep[far] = true;
    keep[n - 1] = true;
    let mut stack = vec![(0, far), (far, n - 1)];
    let mut seg = vec![0.; dim];
    let threshold = tol * tol;
    while let Some((a, b)) = stack.pop() {
        if b - a < 2 {
            continue;
        }
        let base = point(a);
        let mut len2 = 0.;
        for k in 0..dim {
            seg[k] = point(b)[k] - base[k];
            len2 += seg[k] * seg[k];
        }
        let mut best = -1.;
        let mut index = a;
        for i in a + 1..b {
            let q = point(i);
            let mut t = 0.;
            if len2 > 0. {
                for k in 0..dim {
                    t += (q[k] - base[k]) * seg[k];
                }
                t = (t / len2).clamp(0., 1.);
            }
            let mut d2 = 0.;
            for k in 0..dim {
                let mut d = q[k] - base[k];
                if len2 > 0. {
                    d -= t * seg[k];
                }
                d2 += d * d;
            }
            if d2 > best || d2.is_nan() {
                best = d2;
                index = i;
            }
            if d2.is_nan() {
                break;
            }
        }
        if best > threshold {
            keep[index] = true;
            stack.push((a, index));
            stack.push((index, b));
        }
    }
    let kept = keep.iter().filter(|&&v| v).count();
    if kept < 4 {
        return None;
    }
    let mut out = Vec::with_capacity(kept * dim);
    for (i, take) in keep.into_iter().enumerate() {
        if take {
            out.extend_from_slice(point(i));
        }
    }
    Some(out)
}

#[cfg(test)]
#[path = "tests.rs"]
mod tests;
