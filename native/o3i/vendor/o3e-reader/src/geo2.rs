//! FORMAT_V2 §3.2. Positions and attributes have different first-use identities.
use crate::{
    bytes::Reader,
    error::{Code::*, Result},
    streams::*,
};
type Point = [f64; 3];
type Tri = [u32; 3];
#[derive(Debug, Default)]
pub struct Mesh {
    pub p: Vec<Point>,
    pub n: Option<Vec<Point>>,
    pub uv: Option<Vec<[f64; 2]>>,
    pub t: Vec<Tri>,
}
pub struct Geometry {
    pub q_um: u64,
    pub uv_units: u64,
    pub meshes: Vec<Mesh>,
}
pub(crate) fn safe(x: f64) -> Result<f64> {
    if x.abs() <= 9007199254740991.0 {
        Ok(x)
    } else {
        Err(Range.at(0))
    }
}
fn at<T: Copy>(a: &[T], i: u32) -> Result<T> {
    a.get(i as usize).copied().ok_or(Vertex.at(i as usize))
}
fn slot<T>(a: &mut [T], i: u32) -> Result<&mut T> {
    a.get_mut(i as usize).ok_or(Vertex.at(i as usize))
}
fn gather<T: Copy>(v: &[T], [a, b, c]: Tri) -> Result<[T; 3]> {
    Ok([at(v, a)?, at(v, b)?, at(v, c)?])
}

fn indices(r: &mut Reader, nv: usize, nt: usize) -> Result<Vec<Tri>> {
    let mut t = vec_for(nt)?;
    let mut recent = [0u32; 32];
    let mut next = 0u32;
    for _ in 0..nt {
        let mut tri = [0; 3];
        for v in &mut tri {
            let code = size(r.uvar()?)?;
            let used = (next as usize).min(32);
            let (value, idx) = match code {
                0 => {
                    let id = next;
                    next = next.checked_add(1).ok_or(Vertex.at(r.position()))?;
                    (id, 31)
                }
                1..=32 => {
                    let k = code.checked_sub(1).ok_or(Vertex.at(r.position()))?;
                    if k >= used {
                        return Err(Vertex.at(r.position()));
                    }
                    (*recent.get(k).ok_or(Vertex.at(r.position()))?, k)
                }
                _ => {
                    let dist = code.checked_sub(32).ok_or(Vertex.at(r.position()))?;
                    let id = (next as usize)
                        .checked_sub(dist)
                        .ok_or(Vertex.at(r.position()))? as u32;
                    (
                        id,
                        recent
                            .iter()
                            .take(used)
                            .position(|&x| x == id)
                            .unwrap_or(31),
                    )
                }
            };
            recent
                .get_mut(..=idx)
                .ok_or(Vertex.at(r.position()))?
                .rotate_right(1);
            recent[0] = value;
            *v = value;
        }
        t.push(tri);
    }
    if next as usize != nv {
        return Err(Vertex.at(r.position()));
    }
    Ok(t)
}

#[derive(Clone, Copy)]
struct Visit {
    t: u32,
    parent: u32,
    a: u32,
    b: u32,
}
const SEED: u32 = u32::MAX;
fn walk(tp: &[Tri], np: usize) -> Result<Vec<Visit>> {
    // Count and prefix-sum, then fill backwards to leave starts in ascending order.
    let mut starts = filled(sum(np, 1)?, 0usize)?;
    for &p in tp.iter().flatten() {
        let n = slot(&mut starts, p)?;
        *n = sum(*n, 1)?;
    }
    let mut total = 0;
    for x in &mut starts {
        total = sum(total, *x)?;
        *x = total;
    }
    let mut inc = filled(total, 0u32)?;
    for (t, tri) in tp.iter().enumerate().rev() {
        for &p in tri {
            let x = slot(&mut starts, p)?;
            *x = x.checked_sub(1).ok_or(Vertex.at(t))?;
            *inc.get_mut(*x).ok_or(Vertex.at(t))? = t as u32;
        }
    }
    let mut seen = filled(tp.len(), false)?;
    let mut queue = vec_for(tp.len())?;
    let mut head = 0;
    // Bound rescans of pathological high-valence fans.
    let mut work = product(total, 256)?;
    for i in 0..tp.len() {
        let seed = i as u32;
        if at(&seen, seed)? {
            continue;
        }
        *slot(&mut seen, seed)? = true;
        queue.push(Visit {
            t: seed,
            parent: SEED,
            a: 0,
            b: 0,
        });
        while let Some(&Visit { t, .. }) = queue.get(head) {
            head = sum(head, 1)?;
            let [x, y, z] = at(tp, t)?;
            for (a, b) in [(x, y), (y, z), (z, x)] {
                if a == b {
                    continue;
                }
                let start = at(&starts, a)?;
                let stop = at(&starts, a.checked_add(1).ok_or(Vertex.at(i))?)?;
                let list = inc.get(start..stop).ok_or(Vertex.at(i))?;
                work = work.checked_sub(list.len()).ok_or(Budget.at(i))?;
                for &child in list {
                    let done = slot(&mut seen, child)?;
                    if !*done && at(tp, child)?.contains(&b) {
                        *done = true;
                        queue.push(Visit {
                            t: child,
                            parent: t,
                            a,
                            b,
                        });
                    }
                }
            }
        }
    }
    Ok(queue)
}
fn first(tri: Tri, known: &[bool], last: Option<u32>) -> Result<Option<u32>> {
    for v in tri {
        if at(known, v)? {
            return Ok(Some(v));
        }
    }
    Ok(last)
}
fn positions(
    tp: &[Tri],
    order: &[Visit],
    np: usize,
    pid: &[u32],
    r: &mut [Reader; 3],
) -> Result<Vec<Point>> {
    let mut p = filled(np, [0.; 3])?;
    let mut known = filled(np, false)?;
    let mut last = None;
    for &Visit { t, parent, a, b } in order {
        let tri = at(tp, t)?;
        for v in tri {
            if at(&known, v)? {
                continue;
            }
            let mut pred = if parent == SEED {
                first(tri, &known, last)?
                    .map(|x| at(&p, x))
                    .transpose()?
                    .unwrap_or_default()
            } else {
                let pa = at(&p, a)?;
                if let Some(c) = at(tp, parent)?.into_iter().find(|&x| x != a && x != b) {
                    let pb = at(&p, b)?;
                    let pc = at(&p, c)?;
                    let mut q = pa;
                    for ((x, y), z) in q.iter_mut().zip(pb).zip(pc) {
                        *x = *x + y - z;
                    }
                    q
                } else {
                    pa
                }
            };
            for (x, s) in pred.iter_mut().zip(&mut *r) {
                *x = safe(*x + s.svar()? as f64)?;
            }
            *slot(&mut p, v)? = pred;
            *slot(&mut known, v)? = true;
            last = Some(v);
        }
    }
    let mut out = vec_for(pid.len())?;
    for &v in pid {
        out.push(at(&p, v)?);
    }
    Ok(out)
}
fn sub([x, y, z]: Point, [a, b, c]: Point) -> Point {
    [x - a, y - b, z - c]
}
fn cross([x, y, z]: Point, [a, b, c]: Point) -> Point {
    [y * c - z * b, z * a - x * c, x * b - y * a]
}
fn face([a, b, c]: [Point; 3]) -> Point {
    let n @ [x, y, z] = cross(sub(b, a), sub(c, a));
    let len = (x * x + y * y + z * z).sqrt();
    if len > 0. {
        n.map(|q| (127. * (q / len) + 0.5).floor())
    } else {
        [0.; 3]
    }
}
fn bary([a, b, c]: [Point; 3], v: Point, [ua, ub, uc]: [[f64; 2]; 3]) -> [f64; 2] {
    let e = sub(b, a);
    let f = sub(c, a);
    let [x, y, z] = cross(e, f).map(f64::abs);
    let project = |[i, j, k]: Point| {
        if x >= y && x >= z {
            (j, k)
        } else if y >= z {
            (i, k)
        } else {
            (i, j)
        }
    };
    let (bx, by) = project(e);
    let (cx, cy) = project(f);
    let (px, py) = project(sub(v, a));
    let d = bx * cy - cx * by;
    if d == 0. {
        return ua;
    }
    let l = (px * cy - cx * py) / d;
    let m = (bx * py - px * by) / d;
    if !(l.abs() <= 1000. && m.abs() <= 1000.) {
        return ua;
    }
    let mut out = ua;
    for ((u, b), c) in out.iter_mut().zip(ub).zip(uc) {
        *u = (*u + l * (b - *u) + m * (c - *u) + 0.5).floor();
    }
    out
}
fn attributes(
    mesh: &mut Mesh,
    tp: &[Tri],
    order: &[Visit],
    ru: &mut [Reader; 2],
    rn: &mut [Reader; 3],
) -> Result<()> {
    let mut known = filled(mesh.p.len(), false)?;
    let mut last = None;
    for &Visit { t, parent, .. } in order {
        let tri = at(&mesh.t, t)?;
        for (w, q) in tri.into_iter().zip(at(tp, t)?) {
            if at(&known, w)? {
                continue;
            }
            let mut sw = None;
            if parent != SEED {
                for (p, v) in at(tp, parent)?.into_iter().zip(at(&mesh.t, parent)?) {
                    if p == q {
                        sw = Some(v);
                        break;
                    }
                }
            }
            let mut seam = None;
            if let Some(uv) = &mut mesh.uv {
                let mut u = if let Some(v) = sw {
                    at(uv, v)?
                } else if parent != SEED {
                    let s = at(&mesh.t, parent)?;
                    bary(gather(&mesh.p, s)?, at(&mesh.p, w)?, gather(uv, s)?)
                } else {
                    first(tri, &known, last)?
                        .map(|x| at(uv, x))
                        .transpose()?
                        .unwrap_or_default()
                };
                for (x, r) in u.iter_mut().zip(&mut *ru) {
                    *x = safe(*x + r.svar()? as f64)?;
                }
                if let Some(v) = sw {
                    if at(uv, v)? != u {
                        seam = Some(v)
                    }
                }
                *slot(uv, w)? = u;
            }
            if let Some(n) = &mut mesh.n {
                let mut normal = if let Some(v) = seam {
                    at(n, v)?
                } else {
                    face(gather(&mesh.p, tri)?)
                };
                for (x, r) in normal.iter_mut().zip(&mut *rn) {
                    *x += r.svar()? as f64;
                    if x.abs() > 127. {
                        return Err(Normal.at(r.position()));
                    }
                }
                *slot(n, w)? = normal;
            }
            *slot(&mut known, w)? = true;
            last = Some(w);
        }
    }
    Ok(())
}

pub fn decode(data: &[u8]) -> Result<Geometry> {
    let [header, descs, ic, rc, x, y, z, u, v, nx, ny, nz] = split(data)?;
    let mut h = header.expect(4)?;
    if h.uvar()? != 2 {
        return Err(Streams.at(0));
    }
    let count = size(h.uvar()?)?;
    let q_um = h.uvar()?;
    let uv_units = h.uvar()?;
    end(&h)?;
    if count == 0 || q_um == 0 || uv_units == 0 {
        return Err(Count.at(0));
    }
    let mut hd = descs.expect(product(count, 4)?)?;
    if count > 65536 {
        return Err(Budget.at(0));
    }
    let mut specs = vec_for(count)?;
    let (mut corners, mut vertices, mut points, mut tex, mut normals) = (0, 0, 0, 0, 0);
    for i in 0..count {
        let nv = size(hd.uvar()?)?;
        let nt = size(hd.uvar()?)?;
        let flags = hd.uvar()?;
        let np = size(hd.uvar()?)?;
        if flags > 3 || nt == 0 || np == 0 || np > nv || nv > product(nt, 3)? {
            return Err(Mesh.at(i));
        }
        corners = sum(corners, product(nt, 3)?)?;
        vertices = sum(vertices, nv)?;
        points = sum(points, np)?;
        if flags & 2 != 0 {
            tex = sum(tex, nv)?
        }
        if flags & 1 != 0 {
            normals = sum(normals, nv)?
        }
        specs.push((nv, nt, flags, np));
    }
    end(&hd)?;
    let mut indices_r = ic.expect(corners)?;
    let mut refs = rc.expect(vertices)?;
    let mut rp = [x.expect(points)?, y.expect(points)?, z.expect(points)?];
    let mut ru = [u.expect(tex)?, v.expect(tex)?];
    let mut rn = [
        nx.expect(normals)?,
        ny.expect(normals)?,
        nz.expect(normals)?,
    ];
    if vertices > 1 << 20 || corners > 3 << 20 {
        return Err(Budget.at(0));
    }
    let mut meshes = vec_for(count)?;
    for (nv, nt, flags, np) in specs {
        let t = indices(&mut indices_r, nv, nt)?;
        let mut pid = vec_for(nv)?;
        let mut next = 0usize;
        for _ in 0..nv {
            let c = size(refs.uvar()?)?;
            let id = next.checked_sub(c).ok_or(Position.at(refs.position()))?;
            if c == 0 {
                next = sum(next, 1)?;
            }
            pid.push(id as u32);
        }
        if next != np {
            return Err(Position.at(refs.position()));
        }
        let mut tp = vec_for(nt)?;
        for &tri in &t {
            tp.push(gather(&pid, tri)?);
        }
        let order = walk(&tp, np)?;
        let p = positions(&tp, &order, np, &pid, &mut rp)?;
        let mut mesh = Mesh {
            t,
            p,
            ..Mesh::default()
        };
        if flags & 1 != 0 {
            mesh.n = Some(filled(nv, [0.; 3])?)
        }
        if flags & 2 != 0 {
            mesh.uv = Some(filled(nv, [0.; 2])?)
        }
        if flags != 0 {
            attributes(&mut mesh, &tp, &order, &mut ru, &mut rn)?;
        }
        meshes.push(mesh);
    }
    for r in rp.iter().chain(&ru).chain(&rn).chain([&refs, &indices_r]) {
        end(r)?;
    }
    Ok(Geometry {
        q_um,
        uv_units,
        meshes,
    })
}
