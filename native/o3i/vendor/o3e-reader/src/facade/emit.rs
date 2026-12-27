//! Ordered material store. Only append writes vertices and indices. A trace
//! references the actual appended range so it cannot recompute different bits.
use super::{
    geom2d::Point,
    ordinal,
    segments::{Matrix, Segment, Vec3},
};
use crate::{
    error::{Code::*, Result},
    streams::sum,
    value::{name, Value},
};
pub const NONE: u32 = u32::MAX;
#[derive(Clone, Copy)]
pub struct Tag {
    pub seg: u32,
    pub wall: u32,
    pub elem: u32,
    pub etype: u8,
    pub part: u8,
    pub sub: u8,
}
impl Tag {
    pub fn wall(seg: u32, part: u8, sub: u8) -> Self {
        Self {
            seg,
            wall: NONE,
            elem: NONE,
            etype: 0,
            part,
            sub,
        }
    }
}
pub struct Vertex {
    pub p: Vec3,
    pub n: Vec3,
    pub uv: Point,
}
#[derive(Default)]
pub struct Mesh {
    pub name: String,
    pub vertices: Vec<Vertex>,
    pub indices: Vec<u32>,
}
#[cfg(feature = "r25-harness")]
pub struct Append {
    pub tag: Tag,
    pub soup: bool,
    pub slot: usize,
    pub start: usize,
    pub end: usize,
}
pub struct Out<'a> {
    pub tables: &'a Value,
    pub constants: &'a Value,
    mats: Option<&'a Value>,
    roof: Option<&'a Value>,
    stone_repeat: Point,
    meshes: Vec<Mesh>,
    pub rejected: u32,
    #[cfg(feature = "r25-harness")]
    pub trace: Vec<Append>,
    #[cfg(feature = "r25-harness")]
    pub(crate) element_parts: Option<&'a [u8]>,
    total: usize,
    name_bytes: usize,
}
pub fn normal([a, b, c]: Matrix) -> Vec3 {
    let [x, y, z] = [b[0] - a[0], b[1] - a[1], b[2] - a[2]];
    let [u, v, w] = [c[0] - a[0], c[1] - a[1], c[2] - a[2]];
    [y * w - z * v, z * u - x * w, x * v - y * u]
}
pub fn dominant([x, y, z]: Vec3) -> u8 {
    let [x, y, z] = [x.abs(), y.abs(), z.abs()];
    if y > x {
        if z > y {
            2
        } else {
            1
        }
    } else if z > x {
        2
    } else {
        0
    }
}
fn planar(coords: &[Vec3], n: Vec3, [ru, rv]: Point) -> Vec<Point> {
    let axis = dominant(n);
    coords
        .iter()
        .map(|&[x, y, z]| {
            let [u, v] = match axis {
                0 => [y, z],
                1 => [x, z],
                _ => [x, y],
            };
            [u / ru, v / rv]
        })
        .collect()
}
impl<'a> Out<'a> {
    pub fn new(tables: &'a Value, b: &'a Value, stone_repeat: Point) -> Result<Self> {
        let mats = b.get("mats")?.filter(|v| !matches!(v, Value::Null));
        if let Some(m) = mats {
            m.dict()?;
        }
        Ok(Self {
            tables,
            constants: tables.field("const")?,
            mats,
            roof: b.get("roof")?,
            stone_repeat,
            meshes: Vec::new(),
            rejected: 0,
            total: 0,
            name_bytes: 0,
            #[cfg(feature = "r25-harness")]
            trace: Vec::new(),
            #[cfg(feature = "r25-harness")]
            element_parts: None,
        })
    }
    pub fn materials(&self) -> impl Iterator<Item = &Mesh> {
        self.meshes.iter()
    }
    #[cfg(feature = "r25-harness")]
    pub(crate) fn traced_mesh(&self, slot: usize) -> Result<&Mesh> {
        self.meshes.get(slot).ok_or(Count.at(0))
    }
    pub fn constant(&self, key: &str) -> Result<&'a str> {
        self.constants.field(key)?.str()
    }
    fn rename<'b>(&'b self, key: &'b str) -> Result<&'b str> {
        let Some(mats) = self.mats else {
            return Ok(key);
        };
        if key.starts_with(self.constant("LIB_PREFIX")?) {
            return Ok(key);
        }
        if let Some(s) = key.strip_prefix(self.constant("WALL_PREFIX")?) {
            return Value::name_or(mats.get(name(s)?)?, key);
        }
        if key == self.constant("MAT_ROOF")? {
            return Value::name_or(self.roof, key);
        }
        Ok(key)
    }
    pub fn get(&mut self, key: &str) -> Result<usize> {
        let k = self.rename(key)?;
        if let Some(i) = self.meshes.iter().position(|m| m.name == k) {
            return Ok(i);
        }
        let i = self.meshes.len();
        let bytes = sum(self.name_bytes, k.len())?;
        if bytes > 1 << 22 || i >= 1 << 16 {
            return Err(Budget.at(0));
        }
        self.meshes.push(Mesh {
            name: k.to_owned(),
            ..Default::default()
        });
        self.name_bytes = bytes;
        Ok(i)
    }
    pub fn append(
        &mut self,
        slot: usize,
        tag: Tag,
        soup: bool,
        vertices: impl ExactSizeIterator<Item = Vertex>,
    ) -> Result<()> {
        #[cfg(not(feature = "r25-harness"))]
        let _ = tag;
        let n = vertices.len();
        if n < 3 || (soup && n % 3 != 0) {
            return Err(RecordShape.at(0));
        }
        self.total = sum(self.total, n)?;
        if self.total > 1 << 20 {
            return Err(Budget.at(0));
        }
        let m = self.meshes.get_mut(slot).ok_or(Count.at(0))?;
        let start = m.vertices.len();
        let end = sum(start, n)?;
        for v in vertices {
            if !v.p.iter().chain(&v.n).chain(&v.uv).all(|x| x.is_finite()) {
                return Err(RuleNonFinite.at(0));
            }
            m.vertices.push(v);
        }
        if m.vertices.len() != end {
            return Err(Count.at(0));
        }
        let b = ordinal(start)?;
        if soup {
            m.indices.extend(b..ordinal(end)?);
        } else {
            for k in sum(start, 1)?..end.saturating_sub(1) {
                m.indices.extend([b, ordinal(k)?, ordinal(sum(k, 1)?)?]);
            }
        }
        #[cfg(feature = "r25-harness")]
        self.trace.push(Append {
            tag,
            soup,
            slot,
            start,
            end,
        });
        Ok(())
    }
    fn stone_cell(&self, uv: &[Point]) -> Result<Option<&'a str>> {
        if uv.is_empty() {
            return Ok(None);
        }
        for row in self.tables.field("stone_boxes")?.list()? {
            let [key, s, t, u, v] = row.list()? else {
                return Err(TablesParse.at(0));
            };
            let [s, t, u, v] = [s.num()?, t.num()?, u.num()?, v.num()?];
            if uv
                .iter()
                .all(|&[x, y]| x >= s && x <= u && y >= t && y <= v)
            {
                return Ok(Some(
                    key.str()?.strip_prefix("solid_").ok_or(TablesParse.at(0))?,
                ));
            }
        }
        Ok(None)
    }
    pub fn cell(&self, key: &str) -> Result<[Point; 4]> {
        let [s, t, u, v] = self
            .tables
            .field("cells")?
            .get(name(key)?)?
            .ok_or(Cell.at(0))?
            .list()?
        else {
            return Err(TablesParse.at(0));
        };
        let [s, t, u, v] = [s.num()?, t.num()?, u.num()?, v.num()?];
        Ok([[s, t], [u, t], [u, v], [s, v]])
    }
    fn emit(
        &mut self,
        tag: Tag,
        mat: &str,
        seg: &Segment,
        pts: &[Vec3],
        n: Vec3,
        uv: &[Point],
    ) -> Result<()> {
        let stone = if mat == self.constant("MAT_DETAIL")? && self.mats.is_some() {
            self.stone_cell(uv)?
        } else {
            None
        };
        let projected;
        let (slot, uv) = if let Some(s) = stone {
            projected = planar(pts, n, self.stone_repeat);
            (
                self.get(&format!("{}stone_{}", self.constant("LIB_PREFIX")?, s))?,
                projected.as_slice(),
            )
        } else {
            (self.get(mat)?, uv)
        };
        let n = seg.world_n(n);
        self.append(
            slot,
            tag,
            false,
            pts.iter().zip(uv).map(|(&p, &uv)| Vertex {
                p: seg.world(p),
                n,
                uv,
            }),
        )
    }
    #[allow(clippy::too_many_arguments)]
    pub fn quad(
        &mut self,
        tag: Tag,
        mat: &str,
        seg: &Segment,
        mut pts: Vec<Vec3>,
        n: Vec3,
        mut uv: Vec<Point>,
        two_sided: bool,
    ) -> Result<()> {
        #[cfg(feature = "r25-harness")]
        if let Some(parts) = self.element_parts {
            if !parts.chunks_exact(2).any(|p| p == [tag.part, tag.sub]) {
                return Ok(());
            }
        }
        let [a, b, c, ..] = pts.as_slice() else {
            return Err(RecordShape.at(0));
        };
        if pts.len() != uv.len() {
            return Err(RecordShape.at(0));
        }
        let [x, y, z] = normal([*a, *b, *c]);
        if x * n[0] + y * n[1] + z * n[2] < 0. {
            pts.reverse();
            uv.reverse();
        }
        self.emit(tag, mat, seg, &pts, n, &uv)?;
        if two_sided {
            pts.reverse();
            uv.reverse();
            self.emit(tag, mat, seg, &pts, n.map(|x| -x), &uv)?;
        }
        Ok(())
    }
    pub fn box_faces(
        &mut self,
        tag: Tag,
        mat: &str,
        seg: &Segment,
        [a, b, c, d, e, f]: [f64; 6],
        faces: &str,
        uv: Option<[Point; 4]>,
    ) -> Result<()> {
        let uv = uv.unwrap_or([[0., 0.], [1., 0.], [1., 1.], [0., 1.]]);
        for (face, p, n) in [
            (
                'f',
                [[a, c, f], [b, c, f], [b, d, f], [a, d, f]],
                [0., 0., 1.],
            ),
            (
                't',
                [[a, d, f], [b, d, f], [b, d, e], [a, d, e]],
                [0., 1., 0.],
            ),
            (
                'b',
                [[a, c, e], [b, c, e], [b, c, f], [a, c, f]],
                [0., -1., 0.],
            ),
            (
                'l',
                [[a, c, e], [a, c, f], [a, d, f], [a, d, e]],
                [-1., 0., 0.],
            ),
            (
                'r',
                [[b, c, f], [b, c, e], [b, d, e], [b, d, f]],
                [1., 0., 0.],
            ),
        ] {
            if faces.contains(face) {
                self.quad(tag, mat, seg, p.to_vec(), n, uv.to_vec(), false)?;
            }
        }
        Ok(())
    }
}
