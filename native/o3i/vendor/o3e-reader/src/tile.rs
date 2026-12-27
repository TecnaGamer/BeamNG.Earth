//! Tile-level validation. No borrowed input survives begin or add.
use crate::{
    container::{self, Chunk},
    error::{Code::*, Result},
    geo2, hgrd, names, out, pack,
    streams::*,
};

#[derive(Clone, Copy, Default)]
#[repr(C)]
pub struct Info {
    pub flags: u32,
    pub geo_draws: u32,
    pub ranges: [[u32; 2]; 3],
    pub buildings: u32,
    reserved: u32,
}
pub struct Options {
    pub level: u8,
    pub limit: u32,
    pub no_fac: bool,
    pub layout: u8,
    pub max_groups: u16,
    pub origin: Option<[f64; 3]>,
}
pub struct Tile {
    draws: Vec<out::Draw>,
    ids: Vec<u8>,
    level: u8,
    groups: Option<usize>,
    limit: usize,
    hybrid: bool,
    require_fac: bool,
    fac_count: usize,
    vertices: usize,
    indices: usize,
    pub(crate) raw: Vec<u8>,
    float_uv: bool,
}
fn tagged<T>(c: &Chunk, f: impl FnOnce(&[u8]) -> Result<T>) -> Result<T> {
    f(c.payload.ok_or(Argument.at(0))?).map_err(|mut e| {
        e.chunk = c.tag;
        e
    })
}
impl Tile {
    #[cfg(any(feature = "harness", feature = "r25-harness"))]
    pub fn begin(
        bytes: &[u8],
        root: &[u8; 32],
        level: u8,
        limit: u32,
        no_fac: bool,
    ) -> Result<(Self, Info)> {
        Self::begin_layout(bytes, root, level, limit, no_fac, 0, 0)
    }
    #[cfg(any(feature = "harness", feature = "r25-harness"))]
    pub fn begin_layout(
        bytes: &[u8],
        root: &[u8; 32],
        level: u8,
        limit: u32,
        no_fac: bool,
        layout: u8,
        max_groups: u16,
    ) -> Result<(Self, Info)> {
        Self::decode(
            bytes,
            root,
            Options {
                level,
                limit,
                no_fac,
                layout,
                max_groups,
                origin: None,
            },
            None,
            true,
            0,
            None,
        )
    }

    pub fn read(
        bytes: &[u8],
        root: &[u8; 32],
        opts: Options,
        tables: &crate::tables::Tables,
    ) -> Result<(Self, Info)> {
        Self::decode(bytes, root, opts, tables.get(), false, 0, None)
    }

    /// Bind all chunks, including ancillary entries, to opts.level and
    /// the requested grid coordinates before dispatching any payload.
    pub fn read_at(
        bytes: &[u8],
        root: &[u8; 32],
        opts: Options,
        tables: &crate::tables::Tables,
        xy: (i32, i32),
    ) -> Result<(Self, Info)> {
        Self::decode(bytes, root, opts, tables.get(), false, 0, Some(xy))
    }

    pub(crate) fn decode(
        bytes: &[u8],
        root: &[u8; 32],
        opts: Options,
        tables: Option<&crate::value::Value>,
        hybrid: bool,
        legacy_flags: u16,
        xy: Option<(i32, i32)>,
    ) -> Result<(Self, Info)> {
        let Options {
            level,
            limit,
            no_fac,
            layout,
            max_groups,
            origin,
        } = opts;
        let groups = match layout {
            0 if max_groups == 0 => None,
            2 => Some(usize::from(max_groups)),
            _ => return Err(Argument.at(2)),
        };
        if level > 2 || limit == 0 {
            return Err(Argument.at(0));
        }
        let obj = container::read(bytes, root)?;
        let mut parts = [None; 6];
        for c in &obj.chunks {
            if let Some((x, y)) = xy {
                if (c.level, c.x, c.y) != (level, x, y) {
                    return Err(crate::error::Error {
                        chunk: c.tag,
                        ..ChunkKey.at(c.offset)
                    });
                }
            }
            let slot = match &c.tag {
                b"FACD" => 0,
                b"BSHL" => 1,
                b"FMAT" => 2,
                b"GEO2" => 3,
                b"GMAT" => 4,
                b"HGRD" => 5,
                b"GEOM" => {
                    return Err(crate::error::Error {
                        chunk: c.tag,
                        ..Legacy.at(c.offset)
                    })
                }
                // The container already refused unknown critical chunks.
                // Skip ancillary entries only after checking their key.
                _ => continue,
            };
            if xy.is_some() && c.flags == 0 {
                return Err(ChunkFlags.at(c.offset));
            }
            if parts
                .get_mut(slot)
                .ok_or(Argument.at(0))?
                .replace(c)
                .is_some()
            {
                return Err(crate::error::Error {
                    chunk: c.tag,
                    ..Duplicate.at(c.offset)
                });
            }
        }
        let [a, b, c, g, m, h] = parts;
        let mut info = Info::default();
        match (a, b, c) {
            (Some(x), Some(y), Some(z)) => {
                info.flags |= 4;
                info.ranges = [x, y, z].map(|p| [p.offset as u32, p.raw as u32]);
            }
            (None, None, None) => {}
            _ => return Err(FacadeSet.at(0)),
        }
        if g.is_some() != m.is_some() {
            return Err(GeometrySet.at(0));
        }
        if a.is_none() && g.is_none() && h.is_none() {
            return Err(Empty.at(0));
        }
        let mut draws = Vec::new();
        if let (Some(g), Some(m)) = (g, m) {
            info.flags |= 1;
            let geo = tagged(g, geo2::decode)?;
            let names = tagged(m, names::decode)?;
            if names.len() != geo.meshes.len() {
                return Err(MeshNames.at(0));
            }
            draws
                .try_reserve_exact(names.len())
                .map_err(|_| Allocation.at(0))?;
            let frame = pack::geometry_frame(groups.is_some(), geo.meshes.iter(), geo.q_um)?;
            for (src, (name, mesh)) in names.into_iter().zip(geo.meshes).enumerate() {
                draws.push(out::Draw::geometry(
                    0,
                    src,
                    name,
                    pack::on_frame(&mesh, geo.q_um, geo.uv_units, frame)?,
                )?);
            }
        }
        if let Some(h) = h {
            info.flags |= 2;
            let grid = tagged(h, hgrd::decode)?;
            draws
                .try_reserve_exact(grid.len())
                .map_err(|_| Allocation.at(0))?;
            let frame = pack::geometry_frame(groups.is_some(), grid.iter().map(|(_, m)| m), 1000)?;
            for (src, (name, mesh)) in grid.into_iter().enumerate() {
                draws.push(out::Draw::geometry(
                    1,
                    src,
                    name,
                    pack::on_frame(&mesh, 1000, 1, frame)?,
                )?);
            }
        }
        info.geo_draws = draws.len() as u32;
        let mut tile = Self {
            hybrid,
            ids: Vec::new(),
            draws,
            groups,
            level,
            limit: limit as usize,
            require_fac: a.is_some() && !no_fac,
            fac_count: 0,
            vertices: 0,
            indices: 0,
            raw: Vec::new(),
            float_uv: legacy_flags & 8 != 0,
        };
        if tile.require_fac && !hybrid {
            let tables = tables.ok_or(NoTables.at(0))?;
            let origin = origin
                .filter(|o| o.iter().all(|x| x.is_finite()))
                .ok_or(Argument.at(16))?;
            let (Some(x), Some(y), Some(z)) = (a, b, c) else {
                return Err(FacadeSet.at(0));
            };
            let [facd, bshl, fmat] =
                [x, y, z].map(|part| part.payload.ok_or(Argument.at(part.offset)));
            let (meshes, buildings) =
                crate::facade::meshes::expand(tables, [facd?, bshl?, fmat?], origin)?;
            info.buildings = buildings;
            // The container guarantees unique (level, y, x, tag). Unrelated
            // or malformed ancillary records never supply identity.
            if let Some(data) = obj
                .chunks
                .iter()
                .find(|c| &c.tag == b"IDS " && (c.level, c.y, c.x) == (x.level, x.y, x.x))
                .and_then(|c| c.payload)
            {
                tile.ids = out::ids(data, buildings).unwrap_or_default();
            }
            if legacy_flags & 4 != 0 {
                tile.raw = crate::facade::meshes::serialize(&meshes)?;
            }
            for mesh in meshes {
                tile.append(mesh.raw(), &mesh.owners)?;
            }
        }
        Ok((tile, info))
    }
    pub(crate) fn require_packed(&self) -> Result<()> {
        if !self.hybrid {
            return Err(Argument.at(0));
        }
        if self.groups.is_some() {
            return Err(PackedLayout.at(0));
        }
        Ok(())
    }
    pub fn add(&mut self, p: Facade<'_>) -> Result<()> {
        self.require_packed()?;
        if !self.require_fac {
            return Err(Argument.at(0));
        }
        let nv = p.pos.len() / 8;
        let width = if nv > 65535 { 4 } else { 2 };
        let ni = p.idx.len().checked_div(width).ok_or(Count.at(0))?;
        let vertices = sum(self.vertices, nv)?;
        let indices = sum(self.indices, ni)?;
        if vertices > 1 << 20 || indices > 3 << 20 || self.fac_count >= 65536 {
            return Err(Budget.at(0));
        }
        if nv == 0
            || ni == 0
            || ni % 3 != 0
            || p.pos.len() % 8 != 0
            || p.idx.len().checked_rem(width) != Some(0)
            || p.nrm.len() != product(nv, 4)?
            || p.uv.len() != product(nv, if p.half { 4 } else { 8 })?
        {
            return Err(Count.at(0));
        }
        if p.name.len() > 255 {
            return Err(Material.at(0));
        }
        let s = std::str::from_utf8(p.name).map_err(|_| Material.at(0))?;
        if !p.lo.iter().all(|x| x.is_finite()) || !p.step.is_finite() || p.step <= 0. {
            return Err(NonFinite.at(0));
        }
        let mut uv = crate::bytes::Reader::new(p.uv);
        while uv.remaining() != 0 {
            if if p.half {
                uv.u16()? & 0x7c00 == 0x7c00
            } else {
                !f32::from_bits(uv.u32()?).is_finite()
            } {
                return Err(NonFinite.at(0));
            }
        }
        let mut idx = crate::bytes::Reader::new(p.idx);
        while idx.remaining() != 0 {
            let i = if width == 2 {
                idx.u16()? as usize
            } else {
                idx.u32()? as usize
            };
            if i >= nv {
                return Err(Vertex.at(idx.position()));
            }
        }
        let mut name = String::new();
        name.try_reserve_exact(s.len())
            .map_err(|_| Allocation.at(0))?;
        name.push_str(s);
        let copy = |a: &[u8]| -> Result<Vec<u8>> {
            let mut b = vec_for(a.len())?;
            b.extend_from_slice(a);
            Ok(b)
        };
        self.draws.try_reserve(1).map_err(|_| Allocation.at(0))?;
        self.draws.push(out::Draw {
            class: 2,
            owners: Vec::new(),
            src: self.fac_count,
            name,
            source: Vec::new(),
            hi: [0.; 3],
            error: 0.,
            lo: p.lo,
            step: p.step,
            half: p.half,
            data: [copy(p.pos)?, copy(p.nrm)?, copy(p.uv)?, copy(p.idx)?],
        });
        self.fac_count = sum(self.fac_count, 1)?;
        self.vertices = vertices;
        self.indices = indices;
        Ok(())
    }
    pub fn add_raw(&mut self, m: pack::Raw<'_>) -> Result<()> {
        if !self.hybrid {
            return Err(Argument.at(0));
        }
        self.append(m, &[])
    }
    fn append(&mut self, m: pack::Raw<'_>, owners: &[u32]) -> Result<()> {
        if !self.require_fac {
            return Err(Argument.at(0));
        }
        let vertices = self
            .vertices
            .checked_add(m.pos.len())
            .ok_or(RawInput.at(0))?;
        let indices = self
            .indices
            .checked_add(product(m.idx.len(), 3)?)
            .ok_or(RawInput.at(0))?;
        if vertices > 1 << 20 || indices > 3 << 20 {
            return Err(RawInput.at(0));
        }
        let draws = pack::facade(&m, self.groups.is_some(), self.float_uv, owners)?;
        if sum(self.fac_count, draws.len())? > 65536 {
            return Err(RawInput.at(0));
        }
        self.draws
            .try_reserve(draws.len())
            .map_err(|_| Allocation.at(0))?;
        for mut draw in draws {
            draw.src = self.fac_count;
            self.fac_count = sum(self.fac_count, 1)?;
            self.draws.push(draw);
        }
        self.vertices = vertices;
        self.indices = indices;
        Ok(())
    }
    pub fn finish(mut self) -> Result<Vec<u8>> {
        if self.require_fac && self.fac_count == 0 {
            return Err(MissingFacade.at(0));
        }
        if self.groups.is_some() {
            pack::finish(&mut self.draws, self.level)?;
        }
        out::write(
            self.draws,
            self.level,
            self.limit,
            self.groups,
            self.hybrid,
            &self.ids,
        )
    }
}
pub struct Facade<'a> {
    pub name: &'a [u8],
    pub lo: [f64; 3],
    pub step: f64,
    pub half: bool,
    pub pos: &'a [u8],
    pub nrm: &'a [u8],
    pub uv: &'a [u8],
    pub idx: &'a [u8],
}
