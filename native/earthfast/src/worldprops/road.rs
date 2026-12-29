//! Point/road projections for container clearance and billboard orientation.
use numpy::{
    IntoPyArray, PyArray1, PyArray2, PyArrayMethods, PyUntypedArray, PyUntypedArrayMethods,
};
use pyo3::{
    basic::CompareOp::{Gt, Lt},
    prelude::*,
    types::{PyBool, PyFloat, PyInt, PyList, PyTuple},
};

type Obj<'py> = Bound<'py, PyAny>;
type Module<'py> = Bound<'py, PyModule>;

// Ordinary ENU inputs have ample exponent headroom through projection and
// squaring. Leave nonfinite and extreme values to NumPy for seterr semantics.
fn metric(x: f64) -> bool {
    x == 0. || (1e-18..=1e18).contains(&x.abs())
}

fn radius(d: &Obj<'_>) -> Option<f64> {
    if d.cast_exact::<PyFloat>().is_ok() {
        d.extract::<f64>().ok().filter(|&x| metric(x))
    } else {
        let n = d.cast_exact::<PyInt>().ok()?.extract::<i32>().ok()?;
        (n.unsigned_abs() <= 1 << 26).then_some(n as f64)
    }
}

// Only retryable built-in containers and exact arrays can take the borrowed
// path. Generators, array subclasses and nonstandard inputs run once below.
fn roads(lines: &Obj<'_>, mut visit: impl FnMut(&[f64]) -> bool) -> Option<()> {
    if lines.cast_exact::<PyList>().is_err() && lines.cast_exact::<PyTuple>().is_err() {
        return None;
    }
    for line in lines.try_iter().ok()? {
        let line = line.ok()?;
        let xy = pairs(&line)?;
        let xy = xy.try_readonly().ok()?;
        let flat = xy.as_slice().ok()?;
        if flat.len() < 4 {
            continue;
        }
        if !flat.iter().copied().all(metric) {
            return None;
        }
        if visit(flat) {
            break;
        }
    }
    Some(())
}

fn pairs<'a, 'py>(x: &'a Obj<'py>) -> Option<&'a Bound<'py, PyArray2<f64>>> {
    x.cast_exact::<PyUntypedArray>().ok()?;
    let xy = x.cast::<PyArray2<f64>>().ok()?;
    (xy.shape()[1] == 2 && xy.is_c_contiguous() && xy.is_aligned()).then_some(xy)
}

struct Segment {
    x: f64,
    y: f64,
    dx: f64,
    dy: f64,
    len2: f64,
}

impl Segment {
    fn new(edge: &[f64]) -> Self {
        let (x, y) = (edge[0], edge[1]);
        let (dx, dy) = (edge[2] - x, edge[3] - y);
        Self {
            x,
            y,
            dx,
            dy,
            len2: dx * dx + dy * dy,
        }
    }

    fn delta(&self, p: &[f64], denom: f64) -> ([f64; 2], f64) {
        // As in dnp.dot/matmul with k=2, keep both products, addition,
        // division and projection in order. A reciprocal changes rounding.
        // NumPy's axis sum starts from +0, so two -0 products give +0 here too:
        // the sign reaches a zero component of the returned vector.
        let dot = 0. + (p[0] - self.x) * self.dx + (p[1] - self.y) * self.dy;
        let t = (dot / denom).clamp(0., 1.);
        let x = (self.x + t * self.dx) - p[0];
        let y = (self.y + t * self.dy) - p[1];
        ([x, y], x * x + y * y)
    }
}

fn nearest(pt: &Obj<'_>, lines: &Obj<'_>, max_m: &Obj<'_>) -> Option<Option<[f64; 2]>> {
    let r = radius(max_m)?;
    pt.cast_exact::<PyUntypedArray>().ok()?;
    let point = pt.cast::<PyArray1<f64>>().ok()?;
    if point.shape()[0] != 2 || !point.is_aligned() {
        return None;
    }
    let point = point.try_readonly().ok()?;
    let p = point.as_slice().ok()?;
    if !p.iter().copied().all(metric) {
        return None;
    }
    let mut best = r * r;
    let mut answer = None;
    roads(lines, |xy| {
        let mut min = best;
        let mut found = None;
        for edge in xy.windows(4).step_by(2) {
            let seg = Segment::new(edge);
            let (d, d2) = seg.delta(p, seg.len2.max(1e-9));
            if d2 < min {
                min = d2;
                found = Some(d);
            }
        }
        // The half-metre exclusion applies to the nearest segment of
        // each line. If too close, discard the entire line.
        if found.is_some() && min > 0.25 {
            best = min;
            answer = found;
        }
        false
    })?;
    Some(answer)
}

#[derive(Clone, Copy)]
struct Bounds {
    left: f64,
    right: f64,
    bottom: f64,
    top: f64,
}

impl Bounds {
    fn of(xy: &[f64]) -> Self {
        let mut b = Self {
            left: xy[0],
            right: xy[0],
            bottom: xy[1],
            top: xy[1],
        };
        for p in xy[2..].chunks_exact(2) {
            b.left = b.left.min(p[0]);
            b.right = b.right.max(p[0]);
            b.bottom = b.bottom.min(p[1]);
            b.top = b.top.max(p[1]);
        }
        b
    }
    fn padded(self, m: f64) -> Self {
        Self {
            left: self.left - m,
            right: self.right + m,
            bottom: self.bottom - m,
            top: self.top + m,
        }
    }
    fn outside(self, b: Self) -> bool {
        b.right < self.left || b.left > self.right || b.top < self.bottom || b.bottom > self.top
    }
}

fn clearance(pts: &Obj<'_>, lines: &Obj<'_>, dist: &Obj<'_>) -> Option<Vec<bool>> {
    let r = radius(dist)?;
    let points = pairs(pts)?.try_readonly().ok()?;
    let points = points.as_slice().ok()?;
    if points.is_empty() || !points.iter().copied().all(metric) {
        return None;
    }
    let bounds = Bounds::of(points);
    let whole = bounds.padded(r);
    let segment = bounds.padded(r + 1.);
    let mut left = points.len() / 2;
    let mut hit = vec![false; left];
    roads(lines, |xy| {
        if whole.outside(Bounds::of(xy)) {
            return false;
        }
        for edge in xy.windows(4).step_by(2) {
            if segment.outside(Bounds::of(edge)) {
                continue;
            }
            let seg = Segment::new(edge);
            // The yard query replaces only zero, even for very short roads.
            let denom = if seg.len2 == 0. { 1e-9 } else { seg.len2 };
            for (v, p) in hit.iter_mut().zip(points.chunks_exact(2)) {
                if !*v && seg.delta(p, denom).1 < r * r {
                    *v = true;
                    left -= 1;
                    if left == 0 {
                        return true;
                    }
                }
            }
        }
        false
    })?;
    Some(hit)
}

#[pyfunction]
pub(super) fn wp_road_delta<'py>(
    cx: &Module<'py>,
    pt: &Obj<'py>,
    lines: &Obj<'py>,
    max_m: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    numpy::npyffi::is_numpy_2(py);
    if let Some(answer) = nearest(pt, lines, max_m) {
        return Ok(match answer {
            Some(d) => d.to_vec().into_pyarray(py).into_any(),
            None => py.None().into_bound(py),
        });
    }
    // Keep array-level operations for non-f64 dtypes, broadcasting,
    // malformed inputs and warnings. Preserve the result's dtype and shape.
    let mut best = max_m.mul(max_m)?;
    let mut delta = py.None().into_bound(py);
    let np = cx.getattr("np")?;
    let builtin = py.import("builtins")?;
    let slice = builtin.getattr("slice")?;
    let all = slice.call1((py.None(),))?;
    let sum = |x: Obj<'py>| np.call_method1("sum", (x, 1));
    for line in lines.try_iter()? {
        let line = line?;
        if line.len()? < 2 {
            continue;
        }
        let a = line.get_item(slice.call1((-1,))?)?;
        let b = line.get_item(slice.call1((1, py.None()))?)?;
        let ab = b.sub(&a)?;
        let len2 = np.call_method1("maximum", (sum(ab.mul(&ab)?)?, 1e-9))?;
        let ratio = sum(pt.sub(&a)?.mul(&ab)?)?.div(len2)?;
        let t = np.call_method1("clip", (ratio, 0., 1.))?;
        let proj = a.add(t.get_item((&all, py.None()))?.mul(ab)?)?;
        let d = proj.sub(pt)?;
        let d2 = sum(d.mul(&d)?)?;
        let k = builtin.call_method1("int", (np.call_method1("argmin", (&d2,))?,))?;
        if d2.get_item(&k)?.lt(&best)? && d2.get_item(&k)?.gt(0.25)? {
            best = builtin.call_method1("float", (d2.get_item(&k)?,))?;
            delta = d.get_item(k)?;
        }
    }
    Ok(delta)
}

#[pyfunction]
pub(super) fn wp_near_roads<'py>(
    cx: &Module<'py>,
    pts: &Obj<'py>,
    lines: &Obj<'py>,
    dist: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    numpy::npyffi::is_numpy_2(py);
    if let Some(hit) = clearance(pts, lines, dist) {
        return Ok(hit.into_pyarray(py).into_any());
    }
    let np = cx.getattr("np")?;
    let hit = np.call_method1("zeros", (pts.len()?, py.get_type::<PyBool>()))?;
    if pts.len()? == 0 || !lines.is_truthy()? {
        return Ok(hit);
    }
    let lim = dist.mul(dist)?;
    let dnp = cx.getattr("dnp")?;
    let builtin = py.import("builtins")?;
    let slice = builtin.getattr("slice")?;
    let all = slice.call1((py.None(),))?;
    let col = |a: &Obj<'py>, i: usize| a.get_item((&all, i));
    let x0 = col(pts, 0)?.call_method0("min")?;
    let x1 = col(pts, 0)?.call_method0("max")?;
    let y0 = col(pts, 1)?.call_method0("min")?;
    let y1 = col(pts, 1)?.call_method0("max")?;
    for line in lines.try_iter()? {
        let line = line?;
        if line.len()? < 2 {
            continue;
        }
        if col(&line, 0)?
            .call_method0("max")?
            .lt(col(pts, 0)?.call_method0("min")?.sub(dist)?)?
            || col(&line, 0)?
                .call_method0("min")?
                .gt(col(pts, 0)?.call_method0("max")?.add(dist)?)?
            || col(&line, 1)?
                .call_method0("max")?
                .lt(col(pts, 1)?.call_method0("min")?.sub(dist)?)?
            || col(&line, 1)?
                .call_method0("min")?
                .gt(col(pts, 1)?.call_method0("max")?.add(dist)?)?
        {
            continue;
        }
        let a = line.get_item(slice.call1((-1,))?)?;
        let b = line.get_item(slice.call1((1, py.None()))?)?;
        let m = dist.add(1.)?;
        let ends = |f: &str, i| np.call_method1(f, (col(&a, i)?, col(&b, i)?));
        let far = ends("maximum", 0)?
            .rich_compare(x0.sub(&m)?, Lt)?
            .bitor(ends("minimum", 0)?.rich_compare(x1.add(&m)?, Gt)?)?
            .bitor(ends("maximum", 1)?.rich_compare(y0.sub(&m)?, Lt)?)?
            .bitor(ends("minimum", 1)?.rich_compare(y1.add(&m)?, Gt)?)?;
        let near = far.call_method0("__invert__")?;
        for i in np
            .call_method1("flatnonzero", (near,))?
            .call_method0("tolist")?
            .try_iter()?
        {
            let i = i?;
            let ab = b.get_item(&i)?.sub(a.get_item(&i)?)?;
            let len2 = builtin
                .call_method1("float", (dnp.call_method1("dot", (&ab, &ab))?,))?
                .extract::<f64>()?;
            let denom = if len2 == 0. { 1e-9 } else { len2 };
            let dots = dnp.call_method1("matmul", (pts.sub(a.get_item(&i)?)?, &ab))?;
            let t = np.call_method1("clip", (dots.div(denom)?, 0., 1.))?;
            let proj = a
                .get_item(&i)?
                .add(t.get_item((&all, py.None()))?.mul(ab)?)?;
            let sq = dnp.call_method1("sq", (pts.sub(proj)?,))?;
            let mask = np.call_method1("sum", (sq, 1))?.rich_compare(&lim, Lt)?;
            hit.call_method1("__ior__", (mask,))?;
            if hit.call_method0("all")?.is_truthy()? {
                return Ok(hit);
            }
        }
    }
    Ok(hit)
}
