//! Identify isolated oversized flat triangles before model deduplication.
use crate::dmmatmul::{headroom, new_array, no_memory};
use numpy::{PyArray2, PyArrayMethods, PyUntypedArrayMethods};
use pyo3::basic::CompareOp::{Gt, Le, Lt};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PySet, PySlice};
use std::collections::HashMap;

type Obj<'py> = Bound<'py, PyAny>;
struct Limits {
    flat: f64,
    area: f64,
    corner: f64,
    neighbor: f64,
    uses: u8,
}

impl Limits {
    fn read(host: &Obj<'_>) -> Option<Self> {
        let scalar = |key: &str| {
            let n = host
                .getattr(key)
                .ok()?
                .cast_exact::<PyFloat>()
                .ok()?
                .value();
            (n.is_finite() && n >= 0.).then_some(n)
        };
        let area = scalar("_WEDGE_MIN_AREA_M2")?;
        let neighbor = scalar("_WEDGE_NEIGHBOR_AREA_M2")?;
        let corner = scalar("_WEDGE_BBOX_CORNER_TOL")?;
        let uses = host
            .getattr("_WEDGE_MAX_ISOLATED_USES")
            .ok()?
            .cast_exact::<PyInt>()
            .ok()?
            .extract::<u8>()
            .ok()?;
        // The incidence test below counts the candidate itself.
        if area < neighbor || uses == u8::MAX || !(1e-30..=1.).contains(&corner) {
            return None;
        }
        Some(Self {
            flat: scalar("_WEDGE_MAX_FLAT_M")?,
            area,
            corner,
            neighbor,
            uses,
        })
    }
}

fn area(a: [f64; 3], b: [f64; 3], c: [f64; 3]) -> f64 {
    let [x, y, z] = [b[0] - a[0], b[1] - a[1], b[2] - a[2]];
    let [u, v, w] = [c[0] - a[0], c[1] - a[1], c[2] - a[2]];
    let p = y * w - z * v;
    let q = z * u - x * w;
    let r = x * v - y * u;
    // np.cross then dnp.norm(axis=1) reduces the three squares in order.
    0.5 * ((p * p + q * q) + r * r).sqrt()
}

#[derive(Clone, Copy, Default)]
struct Vertex {
    uses: u8,
    large: u8,
}

// Every positive-area triangle has three different indices. For each of
// its vertices a second large incidence is therefore exactly the "other
// real-sized triangle" test. Zero-area repetitions still count toward uses.
fn classify(
    points: &[[f64; 3]],
    faces: &[[i64; 3]],
    lim: &Limits,
    mask: &mut [bool],
) -> Option<()> {
    let mut lo = [f64::INFINITY; 3];
    let mut hi = [f64::NEG_INFINITY; 3];
    for p in points {
        for j in 0..3 {
            let x = p[j];
            // Keep even a one-ulp edge, cross-product cancellation and
            // squared norm away from the subnormal and overflow ranges.
            if x != 0. && !(1e-40..=1e40).contains(&x.abs()) {
                return None;
            }
            lo[j] = lo[j].min(x);
            hi[j] = hi[j].max(x);
        }
    }
    let mut counts = Vec::new();
    counts.try_reserve_exact(points.len()).ok()?;
    counts.resize(points.len(), Vertex::default());
    let mut any = false;
    for (&face, flag) in faces.iter().zip(mask.iter_mut()) {
        let ids = face.map(|i| i as usize);
        if ids.iter().any(|&i| i >= points.len()) {
            return None;
        }
        let [a, b, c] = ids.map(|i| points[i]);
        let flat = a[2].max(b[2]).max(c[2]) - a[2].min(b[2]).min(c[2]) < lim.flat;
        let size = area(a, b, c);
        *flag = flat && size > lim.area;
        any |= *flag;
        for i in ids {
            let state = &mut counts[i];
            state.uses = state.uses.saturating_add(1);
            state.large = state.large.saturating_add(u8::from(size > lim.neighbor));
        }
    }
    if !any {
        return Some(());
    }
    let tol = [0, 1, 2].map(|j| lim.corner * (hi[j] - lo[j]).max(1e-9));
    for (&face, flag) in faces.iter().zip(mask) {
        if !*flag {
            continue;
        }
        let ids = face.map(|i| i as usize);
        if ids.iter().any(|&i| counts[i].uses > lim.uses) {
            *flag = false;
        } else if ids.iter().any(|&i| counts[i].large > 1) {
            *flag = ids.iter().all(|&i| {
                (0..3).all(|j| {
                    let x = points[i][j];
                    (x - lo[j]).abs().min((hi[j] - x).abs()) <= tol[j]
                })
            });
        }
    }
    Some(())
}

fn ordinary<'py>(
    api: &Bound<'py, PyModule>,
    host: &Obj<'py>,
    positions: &Obj<'py>,
    tris: &Obj<'py>,
) -> Option<Obj<'py>> {
    let p = positions.cast_exact::<PyArray2<f64>>().ok()?;
    let t = tris.cast_exact::<PyArray2<i64>>().ok()?;
    if p.shape()[1] != 3
        || t.shape()[1] != 3
        || !p.is_aligned()
        || !t.is_aligned()
        || !p.is_c_contiguous()
        || !t.is_c_contiguous()
    {
        return None;
    }
    if !host
        .getattr("dnp")
        .ok()?
        .getattr("norm")
        .ok()?
        .is(&api.getattr("_norm").ok()?)
    {
        return None;
    }
    let limits = Limits::read(host)?;
    let result = new_array::<bool>(api.py(), &[t.shape()[0]], true).ok()?;
    {
        let p = p.try_readonly().ok()?;
        let t = t.try_readonly().ok()?;
        let mut output = result.try_readwrite().ok()?;
        let points = p.as_slice().ok()?.as_chunks::<3>().0;
        let faces = t.as_slice().ok()?.as_chunks::<3>().0;
        classify(points, faces, &limits, output.as_slice_mut().ok()?)?;
    }
    Some(result.into_any())
}

// Preserve NumPy's indexing, broadcasts and numerical diagnostics for
// unusual inputs. A replaced dnp.norm still sees the original cross array.
fn protocol<'py>(
    host: &Obj<'py>,
    np: &Obj<'py>,
    positions: &Obj<'py>,
    tris: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = host.py();
    let tri = positions.get_item(tris)?;
    let all = py.get_type::<PySlice>().call1((py.None(),))?;
    let z = tri.get_item((&all, &all, 2))?;
    let flat = z
        .call_method1("max", (1,))?
        .sub(z.call_method1("min", (1,))?)?
        .rich_compare(host.getattr("_WEDGE_MAX_FLAT_M")?, Lt)?;
    let edge = |i: i32| tri.get_item((&all, i))?.sub(tri.get_item((&all, 0))?);
    let e0 = edge(1)?;
    let e1 = edge(2)?;
    let kw = PyDict::new(py);
    kw.set_item("axis", 1)?;
    let norm = host.getattr("dnp")?.getattr("norm")?;
    let cross = np.call_method1("cross", (e0, e1))?;
    let area = PyFloat::new(py, 0.5).mul(norm.call((cross,), Some(&kw))?)?;
    let candidate = flat.bitand(area.rich_compare(host.getattr("_WEDGE_MIN_AREA_M2")?, Gt)?)?;
    if !candidate.call_method0("any")?.is_truthy()? {
        return Ok(candidate);
    }
    let flat_ids = tris.call_method1("reshape", (-1,))?;
    let length = py
        .get_type::<PyInt>()
        .call1((tris.call_method0("max")?,))?
        .add(1)?;
    let kw = PyDict::new(py);
    kw.set_item("minlength", length)?;
    let counts = np.call_method("bincount", (flat_ids,), Some(&kw))?;
    let isolated = counts
        .get_item(tris)?
        .rich_compare(host.getattr("_WEDGE_MAX_ISOLATED_USES")?, Le)?
        .call_method1("all", (1,))?;
    let candidate = candidate.call_method1("__iand__", (isolated,))?;
    if !candidate.call_method0("any")?.is_truthy()? {
        return Ok(candidate);
    }
    let lo = positions.call_method1("min", (0,))?;
    let hi = positions.call_method1("max", (0,))?;
    let tol = host
        .getattr("_WEDGE_BBOX_CORNER_TOL")?
        .mul(np.call_method1("maximum", (hi.sub(&lo)?, 1e-9))?)?;
    let d0 = np.call_method1("abs", (tri.sub(lo)?,))?;
    let d1 = np.call_method1("abs", (hi.sub(tri)?,))?;
    let corners = np
        .call_method1("minimum", (d0, d1))?
        .rich_compare(tol, Le)?
        .call_method1("all", (2,))?
        .call_method1("all", (1,))?;
    let mut by_vertex = HashMap::<i64, Vec<usize>>::new();
    let id = |v: Obj<'py>| py.get_type::<PyInt>().call1((v,))?.extract::<i64>();
    for (i, face) in tris.try_iter()?.enumerate() {
        for v in face?.try_iter()? {
            by_vertex.try_reserve(1).map_err(no_memory)?;
            let faces = by_vertex.entry(id(v?)?).or_default();
            faces.try_reserve(1).map_err(no_memory)?;
            faces.push(i);
        }
    }
    let mask = np.call_method1("zeros", (tris.len()?, py.get_type::<PyBool>()))?;
    for i in np
        .call_method1("nonzero", (candidate,))?
        .get_item(0)?
        .try_iter()?
    {
        let i = i?;
        if corners.get_item(&i)?.is_truthy()? {
            mask.set_item(i, true)?;
            continue;
        }
        let others = PySet::empty(py)?;
        for v in tris.get_item(&i)?.try_iter()? {
            if let Some(faces) = by_vertex.get(&id(v?)?) {
                for &other in faces {
                    headroom()?;
                    others.add(other)?;
                }
            }
        }
        others.discard(&i)?;
        let mut isolated = true;
        for other in others.iter() {
            if area
                .get_item(other)?
                .rich_compare(host.getattr("_WEDGE_NEIGHBOR_AREA_M2")?, Gt)?
                .is_truthy()?
            {
                isolated = false;
                break;
            }
        }
        if isolated {
            mask.set_item(i, true)?;
        }
    }
    Ok(mask)
}

#[pyfunction(pass_module)]
pub(super) fn _wedge_mask<'py>(
    api: &Bound<'py, PyModule>,
    positions: &Obj<'py>,
    tris: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let host = api.getattr("_host")?;
    let np = host.getattr("np")?;
    let tris = np.call_method1("asarray", (tris, np.getattr("int64")?))?;
    if tris.len()? == 0 {
        return np.call_method1("zeros", (0, api.py().get_type::<PyBool>()));
    }
    let positions = np.call_method1("asarray", (positions, np.getattr("float64")?))?;
    if let Some(mask) = ordinary(api, &host, &positions, &tris) {
        return Ok(mask);
    }
    protocol(&host, &np, &positions, &tris)
}
