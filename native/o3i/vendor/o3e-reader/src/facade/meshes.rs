//! Tile-wide reader_hook order. Keep only one building in binary64 at a time.
use super::{driver, ordinal, records, shell};
use crate::{
    error::{Code::*, Result},
    pack,
    streams::sum,
    value::Value,
};

#[derive(Default)]
pub(crate) struct Mesh {
    name: String,
    pos: Vec<[f32; 3]>,
    nrm: Vec<[f32; 3]>,
    uv: Vec<[f32; 2]>,
    idx: Vec<[u32; 3]>,
    pub owners: Vec<u32>,
}
impl Mesh {
    pub fn raw(&self) -> pack::Raw<'_> {
        pack::Raw {
            name: self.name.as_bytes(),
            pos: &self.pos,
            nrm: &self.nrm,
            uv: &self.uv,
            idx: &self.idx,
        }
    }
}

#[allow(clippy::cast_possible_truncation)] // The Float32Array store.
fn narrow(x: f64) -> Result<f32> {
    let x = x as f32;
    if !x.is_finite() {
        return Err(RuleNonFinite.at(0));
    }
    Ok(x)
}

pub(crate) fn expand(
    tables: &Value,
    [facd, bshl, fmat]: [&[u8]; 3],
    [east, north, up]: [f64; 3],
) -> Result<(Vec<Mesh>, u32)> {
    let doc = records::facd(facd)?;
    let layouts = doc.field("layouts")?.list()?;
    let shells = shell::decode(bshl, layouts)?;
    let fm = records::fmat(fmat, layouts.len())?;
    let lib = fm.field("lib")?;
    let repeat = lib.field("stone_repeat")?.pair()?;
    let scales = lib.field("uv_scale")?;
    let mut acc: Vec<Mesh> = Vec::new();
    let (mut vertices, mut indices) = (0, 0);
    for (row, ((layout, shell), b)) in layouts
        .iter()
        .zip(shells)
        .zip(fm.field("b")?.list()?)
        .enumerate()
    {
        let owner = ordinal(row)?;
        let (out, _) = driver::expand_building(tables, layout, &shell, b, repeat)?;
        for part in out.materials() {
            let nv = part.vertices.len();
            if nv == 0 {
                continue;
            }
            vertices = sum(vertices, nv)?;
            indices = sum(indices, part.indices.len())?;
            if vertices > 1 << 20 || indices > 3 << 20 || part.name.len() > 255 {
                return Err(RawInput.at(0));
            }
            let mesh = match acc.iter_mut().find(|m| m.name == part.name) {
                Some(m) => m,
                None => {
                    if acc.len() >= 65536 {
                        return Err(RawInput.at(0));
                    }
                    acc.try_reserve(1).map_err(|_| Allocation.at(0))?;
                    acc.push(Mesh {
                        name: part.name.clone(),
                        ..Mesh::default()
                    });
                    acc.last_mut().ok_or(Count.at(0))?
                }
            };
            let [su, sv] = scales
                .get(&part.name)?
                .map(Value::pair)
                .transpose()?
                .unwrap_or([1., 1.]);
            let base = ordinal(mesh.pos.len())?;
            mesh.pos.try_reserve(nv).map_err(|_| Allocation.at(0))?;
            mesh.nrm.try_reserve(nv).map_err(|_| Allocation.at(0))?;
            mesh.uv.try_reserve(nv).map_err(|_| Allocation.at(0))?;
            mesh.idx
                .try_reserve(part.indices.len() / 3)
                .map_err(|_| Allocation.at(0))?;
            mesh.owners
                .try_reserve(part.indices.len() / 3)
                .map_err(|_| Allocation.at(0))?;
            for v in &part.vertices {
                let [x, y, z] = v.p;
                let [a, b, c] = v.n;
                let [u, w] = v.uv;
                mesh.pos
                    .push([narrow(x - east)?, narrow(z - up)?, narrow(-(y - north))?]);
                mesh.nrm.push([narrow(a)?, narrow(c)?, narrow(-b)?]);
                mesh.uv.push([narrow(u * su)?, narrow(w * sv)?]);
            }
            let offset = |i: u32| base.checked_add(i).ok_or(RawInput.at(0));
            let mut tris = part.indices.chunks_exact(3);
            for tri in &mut tris {
                let &[a, b, c] = tri else {
                    return Err(Count.at(0));
                };
                mesh.owners.push(owner);
                mesh.idx.push([offset(a)?, offset(b)?, offset(c)?]);
            }
            if !tris.remainder().is_empty() {
                return Err(Count.at(0));
            }
        }
    }
    Ok((acc, ordinal(layouts.len())?))
}

// The legacy unquantised worker consumes the same L-C byte stream as the
// harness. Only requested for fq=0. All words little endian, no padding.
pub(crate) fn serialize(meshes: &[Mesh]) -> Result<Vec<u8>> {
    let mut size = 4;
    for m in meshes {
        size = sum(size, sum(12, m.name.len())?)?;
        size = sum(size, super::extent(m.pos.len(), 32)?)?;
        size = sum(size, super::extent(m.idx.len(), 12)?)?;
    }
    let mut b = crate::streams::vec_for(size)?;
    b.extend(ordinal(meshes.len())?.to_le_bytes());
    for m in meshes {
        b.extend(ordinal(m.name.len())?.to_le_bytes());
        b.extend(m.name.as_bytes());
        b.extend(ordinal(m.pos.len())?.to_le_bytes());
        b.extend(ordinal(super::extent(m.idx.len(), 3)?)?.to_le_bytes());
        for v in m
            .pos
            .iter()
            .flatten()
            .chain(m.nrm.iter().flatten())
            .chain(m.uv.iter().flatten())
        {
            b.extend(v.to_le_bytes());
        }
        for v in m.idx.iter().flatten() {
            b.extend(v.to_le_bytes());
        }
    }
    Ok(b)
}
