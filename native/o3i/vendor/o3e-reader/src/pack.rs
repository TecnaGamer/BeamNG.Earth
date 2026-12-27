//! Worker gpuMesh layout. Geometry arrives welded, facades arrive as raw f32 rows.
use crate::{
    error::{Code::*, Result},
    fmath::{js_max, js_round},
    geo2::Mesh,
    out::Draw,
    streams::{filled, product, vec_for},
};

pub enum Index {
    Short(Vec<[u16; 3]>),
    Long(Vec<[u32; 3]>),
}
pub struct Packed {
    pub lo: [f64; 3],
    pub step: f64,
    pub error: f64,
    pub pos: Vec<[u16; 4]>,
    pub nrm: Option<Vec<[i8; 4]>>,
    pub uv: Option<Vec<[f32; 2]>>,
    pub index: Index,
}
pub fn geometry(m: &Mesh, q_um: u64, uv_units: u64) -> Result<Packed> {
    on_frame(m, q_um, uv_units, None)
}

#[derive(Clone, Copy)]
pub(crate) struct Frame {
    lo: [f64; 3],
    step: f64,
}
// A UV partition can change which signed zero arrives first. Prefer -0
// on shared facade minima. Classic frames preserve first occurrence.
fn lower(x: f64, low: f64, shared: bool) -> bool {
    x < low || (shared && x == low && x.is_sign_negative())
}
impl Frame {
    fn new(points: impl Iterator<Item = [f64; 3]>, snap: bool) -> Result<Self> {
        let mut lo = [f64::INFINITY; 3];
        let mut hi = [f64::NEG_INFINITY; 3];
        for p in points {
            for ((l, h), x) in lo.iter_mut().zip(&mut hi).zip(p) {
                if !x.is_finite() {
                    return Err(NonFinite.at(0));
                }
                if lower(x, *l, snap) {
                    *l = x;
                }
                if x > *h {
                    *h = x;
                }
            }
        }
        if !lo[0].is_finite() {
            return Err(Count.at(0));
        }
        if snap {
            lo = lo.map(|x| (x * 1000.).floor() / 1000.);
        }
        Ok(Self {
            lo,
            step: step_for(lo, hi),
        })
    }
}
fn step_for(lo: [f64; 3], hi: [f64; 3]) -> f64 {
    hi.iter().zip(lo).fold(1e-3, |s, (h, l)| js_max(s, h - l)) / 65535.
}
fn metres([x, y, z]: [f64; 3], q_um: u64) -> [f64; 3] {
    let s = q_um as f64 / 1e6;
    [x * s, z * s, -y * s]
}
pub(crate) fn geometry_frame<'a>(
    enabled: bool,
    meshes: impl Iterator<Item = &'a Mesh>,
    q_um: u64,
) -> Result<Option<Frame>> {
    if !enabled {
        return Ok(None);
    }
    let mut points = meshes.flat_map(|m| m.p.iter().copied()).peekable();
    if points.peek().is_none() {
        return Ok(None);
    }
    // Format 2 geometry minima are exact millimetre quanta. Never floor
    // the converted doubles, which may lie just below the integer grid.
    if q_um != 1000 {
        return Err(Position.at(0));
    }
    Frame::new(points.map(|p| metres(p, q_um)), false).map(Some)
}
fn quantum(x: f64, l: f64, step: f64) -> u16 {
    // Float-to-u16 conversion saturates at both endpoints.
    js_round((x - l) / step) as u16
}
fn deviation(q: u16, x: f64, l: f64, step: f64) -> f64 {
    (f64::from((f64::from(q) * step + l) as f32) - x).abs()
}
pub(crate) fn on_frame(
    m: &Mesh,
    q_um: u64,
    uv_units: u64,
    shared: Option<Frame>,
) -> Result<Packed> {
    let nv = m.p.len();
    if nv == 0 || q_um == 0 || uv_units == 0 {
        return Err(Count.at(0));
    }
    let point = |p| metres(p, q_um);
    let Frame { lo, step } = match shared {
        Some(f) => f,
        None => Frame::new(m.p.iter().copied().map(point), false)?,
    };
    let mut pos = vec_for(nv)?;
    let mut error = 0.;
    for &p in &m.p {
        let mut row = [0; 4];
        for ((dst, x), l) in row.iter_mut().zip(point(p)).zip(lo) {
            *dst = quantum(x, l, step);
            error = js_max(error, deviation(*dst, x, l, step));
            if !error.is_finite() {
                return Err(NonFinite.at(0));
            }
        }
        pos.push(row);
    }
    let mut nrm = None;
    if let Some(n) = &m.n {
        if n.len() != nv {
            return Err(Count.at(0));
        }
        let mut out = vec_for(nv)?;
        for &[x, y, z] in n {
            if ![x, y, z].iter().all(|a| a.abs() <= 127.) {
                return Err(Normal.at(0));
            }
            out.push([x as i8, z as i8, -y as i8, 0]);
        }
        nrm = Some(out);
    }
    let mut uv = None;
    if let Some(tex) = &m.uv {
        if tex.len() != nv {
            return Err(Count.at(0));
        }
        let mut out = vec_for(nv)?;
        for coord in tex {
            let row = coord.map(|x| (x / uv_units as f64) as f32);
            if !row.iter().all(|x| x.is_finite()) {
                return Err(NonFinite.at(0));
            }
            out.push(row);
        }
        uv = Some(out);
    }
    if m.t.iter().flatten().any(|&i| i as usize >= nv) {
        return Err(Vertex.at(0));
    }
    let index = if nv <= 65535 {
        let mut out = vec_for(m.t.len())?;
        for tri in &m.t {
            out.push(tri.map(|i| i as u16));
        }
        Index::Short(out)
    } else {
        let mut out = vec_for(m.t.len())?;
        out.extend_from_slice(&m.t);
        Index::Long(out)
    };
    Ok(Packed {
        lo,
        step,
        error,
        pos,
        nrm,
        uv,
        index,
    })
}

// Facades arrive in the renderer's coordinate system, before welding.

pub struct Raw<'a> {
    pub name: &'a [u8],
    pub pos: &'a [[f32; 3]],
    pub nrm: &'a [[f32; 3]],
    pub uv: &'a [[f32; 2]],
    pub idx: &'a [[u32; 3]],
}

const UV_LIMIT: f64 = 1. / 2048.;
const NONE: u32 = u32::MAX;

// Shifted coordinates are nonnegative. Preserve the sign of zero. In the
// subnormal range include the implicit leading one in the rounded mantissa.
fn half(x: f32) -> u16 {
    let bits = x.to_bits();
    let sign = ((bits >> 16) & 0x8000) as u16;
    let exponent = (bits >> 23) & 255;
    let (base, shift) = match exponent {
        0..=101 => return sign,
        102..=112 => ((bits & 0x7fffff) | 0x800000, 126u32.abs_diff(exponent)),
        113..=142 => (bits.wrapping_sub(112 << 23), 13),
        _ => return sign | 0x7c00,
    };
    let high = base >> shift;
    let mid = (1u32 << shift) >> 1;
    let rem = base & (1u32 << shift).wrapping_sub(1);
    sign | high.wrapping_add(u32::from(rem > mid || (rem == mid && high & 1 != 0))) as u16
}

fn decoded(h: u16) -> f64 {
    let b = u32::from(h & 0x7fff);
    match b {
        0..=1023 => f64::from(b) / 16777216.,
        0x7c00.. => f64::INFINITY,
        _ => f64::from(f32::from_bits((b << 13).wrapping_add(112 << 23))),
    }
}

struct Vertex {
    source: usize,
    parent: usize,
    min: [f32; 2],
    shifted: [f32; 2],
    halves: [u16; 2],
    float: bool,
    float_error: bool,
    local: u32,
}

fn root(v: &mut [Vertex], mut i: usize) -> Result<usize> {
    loop {
        let p = v.get(i).ok_or(RawInput.at(0))?.parent;
        if p == i {
            return Ok(i);
        }
        let next = v.get(p).ok_or(RawInput.at(0))?.parent;
        v.get_mut(i).ok_or(RawInput.at(0))?.parent = next;
        i = next;
    }
}

fn weld(m: &Raw<'_>) -> Result<(Vec<Vertex>, Vec<u32>)> {
    let nv = m.pos.len();
    let mut verts = vec_for(nv)?;
    let mut remap = vec_for(nv)?;
    // Keep only source row numbers in the probe table. Verify all eight
    // words on a hit, including signed zeros. Bound probe chains by sending
    // colliding tails to a separate map with the standard library hasher.
    let cap = product(nv, 2)?
        .checked_next_power_of_two()
        .ok_or(Allocation.at(0))?;
    let mask = cap.wrapping_sub(1);
    let mut slots = filled(cap, NONE)?;
    let mut overflow = std::collections::HashMap::new();
    for (i, ((&p, &n), &uv)) in m.pos.iter().zip(m.nrm).zip(m.uv).enumerate() {
        if !p.into_iter().chain(n).chain(uv).all(f32::is_finite) {
            return Err(RawInput.at(i));
        }
        let key = (
            p.map(f32::to_bits),
            n.map(f32::to_bits),
            uv.map(f32::to_bits),
        );
        let hash = key
            .0
            .into_iter()
            .chain(key.1)
            .chain(key.2)
            .fold(0x811c9dc5u32, |h, x| (h ^ x).wrapping_mul(0x01000193));
        let mut slot = (hash ^ (hash >> 16)) as usize & mask;
        let mut found = None;
        for _ in 0..32 {
            let cell = slots.get_mut(slot).ok_or(RawInput.at(i))?;
            if *cell == NONE {
                *cell = i as u32;
                found = Some(verts.len() as u32);
                break;
            }
            let j = *cell as usize;
            if m.pos.get(j).ok_or(RawInput.at(j))?.map(f32::to_bits) == key.0
                && m.nrm.get(j).ok_or(RawInput.at(j))?.map(f32::to_bits) == key.1
                && m.uv.get(j).ok_or(RawInput.at(j))?.map(f32::to_bits) == key.2
            {
                found = Some(*remap.get(j).ok_or(RawInput.at(j))?);
                break;
            }
            slot = slot.wrapping_add(1) & mask;
        }
        let id = if let Some(id) = found {
            id
        } else {
            overflow.try_reserve(1).map_err(|_| Allocation.at(0))?;
            *overflow.entry(key).or_insert(verts.len() as u32)
        };
        if id as usize == verts.len() {
            let parent = verts.len();
            verts.push(Vertex {
                source: i,
                parent,
                min: [f32::INFINITY; 2],
                shifted: [0.; 2],
                halves: [0; 2],
                float: false,
                float_error: false,
                local: NONE,
            });
        }
        remap.push(id);
    }
    Ok((verts, remap))
}

fn components(m: &Raw<'_>, v: &mut [Vertex], remap: &[u32]) -> Result<()> {
    for &[a, b, c] in m.idx {
        let id = |i: u32| {
            remap
                .get(i as usize)
                .copied()
                .ok_or(RawInput.at(i as usize))
        };
        let a = root(v, id(a)? as usize)?;
        for i in [b, c] {
            let p = root(v, id(i)? as usize)?;
            v.get_mut(p).ok_or(RawInput.at(0))?.parent = a;
        }
    }
    for i in 0..v.len() {
        let p = root(v, i)?;
        let row = v.get_mut(i).ok_or(RawInput.at(i))?;
        row.parent = p;
        let uv = *m.uv.get(row.source).ok_or(RawInput.at(i))?;
        let component = v.get_mut(p).ok_or(RawInput.at(p))?;
        for (l, x) in component.min.iter_mut().zip(uv) {
            if x < *l {
                *l = x
            }
        }
    }
    for i in 0..v.len() {
        let row = v.get(i).ok_or(RawInput.at(i))?;
        let parent = row.parent;
        let min = v.get(parent).ok_or(RawInput.at(i))?.min;
        let uv = *m.uv.get(row.source).ok_or(RawInput.at(i))?;
        let row = v.get_mut(i).ok_or(RawInput.at(i))?;
        let mut float = false;
        for (((s, h), x), l) in row.shifted.iter_mut().zip(&mut row.halves).zip(uv).zip(min) {
            let f = f64::from(l).floor();
            let x = f64::from(x);
            *s = (x - f) as f32;
            *h = half(*s);
            float |= (decoded(*h) + f - x).abs() > UV_LIMIT;
            row.float_error |= (f64::from((f64::from(*s) + f) as f32) - x).abs() > UV_LIMIT;
        }
        v.get_mut(parent).ok_or(RawInput.at(i))?.float |= float;
    }
    Ok(())
}

struct Part {
    owners: Vec<u32>,
    vertices: Vec<usize>,
    indices: Vec<u32>,
    lo: [f64; 3],
    hi: [f64; 3],
}
impl Part {
    fn new(nv: usize, ni: usize) -> Result<Self> {
        Ok(Self {
            owners: Vec::new(),
            vertices: vec_for(nv)?,
            indices: vec_for(ni)?,
            lo: [f64::INFINITY; 3],
            hi: [f64::NEG_INFINITY; 3],
        })
    }

    fn corner(&mut self, m: &Raw<'_>, v: &mut [Vertex], id: usize, shared: bool) -> Result<()> {
        let row = v.get_mut(id).ok_or(RawInput.at(id))?;
        if row.local == NONE {
            row.local = self.vertices.len() as u32;
            self.vertices.push(id);
            let p = m.pos.get(row.source).ok_or(RawInput.at(id))?;
            for ((l, h), x) in self.lo.iter_mut().zip(&mut self.hi).zip(p.map(f64::from)) {
                if lower(x, *l, shared) {
                    *l = x
                }
                if x > *h {
                    *h = x
                }
            }
        }
        self.indices.push(row.local);
        Ok(())
    }

    fn draw(self, m: &Raw<'_>, v: &[Vertex], half_uv: bool, shared: bool) -> Result<Draw> {
        let nv = self.vertices.len();
        let step = step_for(self.lo, self.hi);
        let mut source = vec_for(if shared { nv } else { 0 })?;
        let mut pos = vec_for(product(nv, 8)?)?;
        let mut nrm = vec_for(product(nv, 4)?)?;
        let mut uv = vec_for(product(nv, if half_uv { 4 } else { 8 })?)?;
        for id in self.vertices {
            let row = v.get(id).ok_or(RawInput.at(id))?;
            let p = m.pos.get(row.source).ok_or(RawInput.at(id))?;
            if shared {
                source.push(*p);
            } else {
                for (x, l) in p.map(f64::from).into_iter().zip(self.lo) {
                    let q = quantum(x, l, step);
                    if deviation(q, x, l, step) * 1000. > 2. {
                        return Err(RawInput.at(id));
                    }
                    pos.extend_from_slice(&q.to_le_bytes());
                }
                pos.extend_from_slice(&[0, 0]);
            }
            let [x, y, z] = m.nrm.get(row.source).ok_or(RawInput.at(id))?.map(f64::from);
            let len = (x * x + y * y + z * z).sqrt();
            if len > 1e-9 {
                for a in [x, y, z] {
                    nrm.push(js_round(a / len * 127.) as i8 as u8);
                }
                nrm.push(0);
            } else {
                nrm.extend_from_slice(&[0, 127, 0, 0]);
            }
            if half_uv {
                for h in row.halves {
                    uv.extend_from_slice(&h.to_le_bytes());
                }
            } else {
                if row.float_error {
                    return Err(RawInput.at(id));
                }
                for x in row.shifted {
                    uv.extend_from_slice(&x.to_le_bytes());
                }
            }
        }
        let short = nv <= 65535;
        let mut idx = vec_for(product(self.indices.len(), if short { 2 } else { 4 })?)?;
        for i in self.indices {
            if short {
                idx.extend_from_slice(&(i as u16).to_le_bytes());
            } else {
                idx.extend_from_slice(&i.to_le_bytes());
            }
        }
        let mut name = String::new();
        name.try_reserve_exact(m.name.len())
            .map_err(|_| Allocation.at(0))?;
        name.push_str(std::str::from_utf8(m.name).map_err(|_| Material.at(0))?);
        Ok(Draw {
            class: 2,
            owners: self.owners,
            src: 0,
            name,
            source,
            hi: self.hi,
            error: 0.,
            lo: self.lo,
            step,
            half: half_uv,
            data: [pos, nrm, uv, idx],
        })
    }
}

pub(crate) fn facade(
    m: &Raw<'_>,
    shared: bool,
    float_uv: bool,
    owners: &[u32],
) -> Result<Vec<Draw>> {
    let nv = m.pos.len();
    if nv == 0 || nv != m.nrm.len() || nv != m.uv.len() || m.idx.is_empty() || m.name.len() > 255 {
        return Err(RawInput.at(0));
    }
    let (mut v, remap) = weld(m)?;
    components(m, &mut v, &remap)?;
    let mut rows = owners.iter();
    let ni = product(m.idx.len(), 3)?;
    let mut halves = Part::new(v.len(), ni)?;
    let mut floats = Part::new(v.len(), ni)?;
    for tri in m.idx {
        let id = |i: u32| {
            remap
                .get(i as usize)
                .map(|&j| j as usize)
                .ok_or(RawInput.at(i as usize))
        };
        let [a, b, c] = *tri;
        let a = id(a)?;
        let p = v.get(a).ok_or(RawInput.at(a))?.parent;
        let part = if float_uv || v.get(p).ok_or(RawInput.at(p))?.float {
            &mut floats
        } else {
            &mut halves
        };
        if let Some(&owner) = rows.next() {
            part.owners.try_reserve(1).map_err(|_| Allocation.at(0))?;
            part.owners.push(owner);
        }
        for j in [a, id(b)?, id(c)?] {
            part.corner(m, &mut v, j, shared)?;
        }
    }
    let mut draws = vec_for(2)?;
    for (part, h) in [(halves, true), (floats, false)] {
        if !part.indices.is_empty() {
            draws.push(part.draw(m, &v, h, shared)?);
        }
    }
    Ok(draws)
}

pub(crate) fn finish(draws: &mut [Draw], level: u8) -> Result<()> {
    let mut points = draws
        .iter()
        .filter(|d| d.class == 2)
        .flat_map(|d| [d.lo, d.hi])
        .peekable();
    if points.peek().is_some() {
        let Frame { lo, step } = Frame::new(points, true)?;
        for d in draws.iter_mut().filter(|d| d.class == 2) {
            d.lo = lo;
            d.step = step;
            let mut worst = 0.;
            let pos = &mut d.data[0];
            for p in std::mem::take(&mut d.source) {
                let mut row = [0u8; 8];
                for ((x, l), dst) in p
                    .map(f64::from)
                    .into_iter()
                    .zip(lo)
                    .zip(row.chunks_exact_mut(2))
                {
                    let q = quantum(x, l, step);
                    let error = deviation(q, x, l, step);
                    if error > worst {
                        worst = error;
                    }
                    dst.copy_from_slice(&q.to_le_bytes());
                }
                pos.extend_from_slice(&row);
            }
            d.error = worst;
        }
    }
    for d in draws {
        let budget = if level < 2 && d.class != 2 {
            3100.
        } else {
            2000.
        };
        if d.error * 1e6 > budget {
            return Err(FrameError.at(d.class as usize));
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn shared_ties_clamp_and_snap() -> Result<()> {
        let f = Frame::new([[-0.0001, 0., 0.], [1., 0., 0.]].into_iter(), true)?;
        assert_eq!(f.lo, [-0.001, 0., 0.]);
        assert_eq!(f.step, 1.001 / 65535.);
        assert_eq!(quantum(0.5, 0., 1.), 1);
        assert_eq!(quantum(-1., 0., 1.), 0);
        assert_eq!(quantum(65536., 0., 1.), 65535);
        let p = [[0., 0., 0.], [1. / 2048., 0., 0.], [65535. / 1024., 0., 0.]];
        let m = Raw {
            name: b"x",
            pos: &p,
            nrm: &[[0.; 3]; 3],
            uv: &[[0.; 2]; 3],
            idx: &[[0, 1, 2]],
        };
        let mut draws = facade(&m, true, false, &[0])?;
        finish(&mut draws, 2)?;
        let d = draws.first().expect("tie");
        assert_eq!(d.data[0].get(8..10), Some([1, 0].as_slice()));
        assert_eq!(d.error, 1. / 2048.);
        Ok(())
    }

    #[test]
    fn measured_budgets() -> Result<()> {
        for (level, width, fail) in [
            (2, 263000., true),
            (0, 407000., true),
            (1, 350000., false),
            (2, 250000., false),
        ] {
            let m = Mesh {
                p: vec![[0.; 3], [width / 2., 0., 0.], [width, 0., 0.]],
                t: vec![[0, 1, 2]],
                ..Mesh::default()
            };
            let frame = geometry_frame(true, std::iter::once(&m), 1000)?;
            let mut d = Draw::geometry(0, 0, String::new(), on_frame(&m, 1000, 1, frame)?)?;
            assert_eq!(
                finish(std::slice::from_mut(&mut d), level)
                    .err()
                    .map(|e| e.code),
                fail.then_some(FrameError)
            );
        }
        Ok(())
    }

    #[test]
    fn binary16_roundtrip_and_midpoints() {
        for h in 0..0x7bffu16 {
            let x = decoded(h);
            let y = decoded(h.saturating_add(1));
            assert_eq!(half(x as f32), h);
            assert_eq!(half(((x + y) * 0.5) as f32), h.saturating_add(h & 1));
        }
        assert_eq!(half(-0.), 0x8000);
        assert_eq!(half(65504.), 0x7bff);
        assert_eq!(half(65520.), 0x7c00);
    }

    #[test]
    fn weld_bits_stable_partition_and_corner_order() {
        let m = Raw {
            name: b"wall",
            pos: &[
                [0., 0., 0.],
                [-0., 0., 0.],
                [0., 0., 0.],
                [1., 0., 0.],
                [2., 0., 0.],
                [3., 0., 0.],
            ],
            nrm: &[[0.; 3]; 6],
            uv: &[
                [0.; 2],
                [0.; 2],
                [0.; 2],
                [-1.25, 0.],
                [8.1259, 0.],
                [1., 0.],
            ],
            idx: &[[3, 4, 3], [1, 2, 0], [5, 3, 5], [2, 1, 1]],
        };
        let draws = facade(&m, false, false, &[0, 1, 2, 3]).expect("valid fixture");
        let [h, f] = draws.as_slice() else {
            panic!("expected both parts")
        };
        assert!(h.half && !f.half);
        assert_eq!(h.owners, [1, 3]);
        assert_eq!(f.owners, [0, 2]);
        let forced = facade(&m, false, true, &[0, 1, 2, 3]).expect("force float");
        let [one] = forced.as_slice() else {
            panic!("expected one part")
        };
        assert_eq!(one.owners, [0, 1, 2, 3]);
        assert_eq!(h.lo[0].to_bits(), (-0_f64).to_bits());
        assert_eq!(h.step, 0.001 / 65535.);
        assert_eq!(h.data[1], [0, 127, 0, 0, 0, 127, 0, 0]);
        assert_eq!(h.data[3], [0, 0, 1, 0, 1, 0, 1, 0, 0, 0, 0, 0]);
        assert_eq!(f.data[3], [0, 0, 1, 0, 0, 0, 2, 0, 0, 0, 2, 0]);
        assert_eq!(f.data[2].get(..4), Some(0.75f32.to_le_bytes().as_slice()));
    }

    #[test]
    fn long_probe_chain_preserves_first_occurrence() -> Result<()> {
        // Only the top byte changes. The folded hash has identical low
        // eight bits for all 48 keys at capacity 256, crossing the probe cap.
        let pos: Vec<_> = (0..48u32)
            .chain((0..48u32).rev())
            .map(|x| [f32::from_bits(x << 24), 0., 0.])
            .collect();
        let m = Raw {
            name: b"x",
            pos: &pos,
            nrm: &[[0.; 3]; 96],
            uv: &[[0.; 2]; 96],
            idx: &[[0; 3]],
        };
        let (v, remap) = weld(&m)?;
        assert_eq!(v.len(), 48);
        assert!(remap.into_iter().eq((0..48).chain((0..48).rev())));
        Ok(())
    }

    #[test]
    fn raw_refuses_bad_rows_and_unused_nonfinite() {
        let mut m = Raw {
            name: b"x",
            pos: &[[0.; 3]; 2],
            nrm: &[[0.; 3]; 2],
            uv: &[[0.; 2], [f32::NAN, 0.]],
            idx: &[[0; 3]],
        };
        assert_eq!(
            facade(&m, false, false, &[])
                .err()
                .expect("invalid fixture")
                .code,
            RawInput
        );
        m.uv = &[[0.; 2]];
        assert_eq!(
            facade(&m, false, false, &[])
                .err()
                .expect("invalid fixture")
                .code,
            RawInput
        );
        m.uv = &[[0.; 2]; 2];
        m.idx = &[[0, 1, 2]];
        assert_eq!(
            facade(&m, false, false, &[])
                .err()
                .expect("invalid fixture")
                .code,
            RawInput
        );
    }
}
