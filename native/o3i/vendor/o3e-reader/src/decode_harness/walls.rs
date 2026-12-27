//! Harness only. Frame each building's tap, mesh arrays and segment state
//! independently. Never expose the writer on a failed building.
use super::{field, Writer};
use crate::{
    bytes::Reader,
    error::{Code::*, Result},
    facade::{
        driver,
        emit::{Out, Tag},
        records,
        segments::Segment,
        shell,
    },
    streams::sum,
    tables::Tables,
};

impl Writer {
    fn raw(&mut self, b: &[u8]) -> Result<()> {
        self.room(b.len())?;
        self.0.extend_from_slice(b);
        Ok(())
    }
    fn word(&mut self, n: usize) -> Result<()> {
        self.raw(&u32::try_from(n).map_err(|_| Count.at(0))?.to_le_bytes())
    }
    fn text(&mut self, s: &str) -> Result<()> {
        self.word(s.len())?;
        self.raw(s.as_bytes())
    }
    fn floats(&mut self, a: &[f64]) -> Result<()> {
        for x in a {
            self.raw(&x.to_le_bytes())?;
        }
        Ok(())
    }
    fn section(&mut self, f: impl FnOnce(&mut Self) -> Result<()>) -> Result<()> {
        let start = self.0.len();
        self.word(0)?;
        let pos = sum(start, 4)?;
        f(self)?;
        let n = u32::try_from(self.0.len().saturating_sub(pos)).map_err(|_| Count.at(0))?;
        self.0
            .get_mut(start..pos)
            .ok_or(Count.at(0))?
            .copy_from_slice(&n.to_le_bytes());
        Ok(())
    }
    fn tap(&mut self, o: &Out) -> Result<()> {
        for r in &o.trace {
            let m = o.traced_mesh(r.slot)?;
            let t = r.tag;
            self.raw(&[u8::from(r.soup), t.etype, t.part, t.sub])?;
            for n in [t.seg, t.wall, t.elem] {
                self.raw(&n.to_le_bytes())?;
            }
            let vs = m.vertices.get(r.start..r.end).ok_or(Count.at(0))?;
            self.word(vs.len())?;
            self.text(&m.name)?;
            for v in vs {
                self.floats(&v.p)?;
                self.floats(&v.n)?;
                self.floats(&v.uv)?;
            }
        }
        self.raw(&o.rejected.to_le_bytes())
    }
    fn arrays(&mut self, o: &Out) -> Result<()> {
        let order: Vec<_> = o.materials().collect();
        self.word(order.len())?;
        for m in order {
            self.text(&m.name)?;
            self.word(m.vertices.len())?;
            for v in &m.vertices {
                self.floats(&v.p)?;
            }
            for v in &m.vertices {
                self.floats(&v.n)?;
            }
            for v in &m.vertices {
                self.floats(&v.uv)?;
            }
            self.word(m.indices.len())?;
            for k in &m.indices {
                self.raw(&k.to_le_bytes())?;
            }
        }
        self.raw(&o.rejected.to_le_bytes())
    }
    fn segments(&mut self, segs: &[Segment]) -> Result<()> {
        self.word(segs.len())?;
        for s in segs {
            self.floats(&s.n)?;
            self.floats(&s.r)?;
            self.floats(&s.o)?;
            self.floats(&[s.d, s.phase, s.u0, s.u1, s.v0, s.v1, s.u1 - s.u0])?;
            self.word(s.src.len())?;
            for t in &s.src {
                for p in t.xyz {
                    self.floats(&p)?;
                }
                for p in t.uv {
                    self.floats(&p)?;
                }
            }
            self.floats(&s.region.bounds)?;
            self.word(s.region.faces.len())?;
            for f in &s.region.faces {
                for p in f.tri {
                    self.floats(&p)?;
                }
                self.floats(&f.lo)?;
                self.floats(&f.hi)?;
            }
        }
        Ok(())
    }
}

// Exercise Out directly while the element dispatcher is stubbed.
fn probe(o: &mut Out, s: &Segment) -> Result<()> {
    let mat = o.constant("MAT_DETAIL")?;
    let uv = o.cell("solid_stone_light")?;
    let tag = Tag {
        seg: 0,
        wall: 0,
        elem: 0,
        etype: 15,
        part: 39,
        sub: 0,
    };
    o.box_faces(tag, mat, s, [1., 3., 2., 4., 0., 0.75], "rfblt", Some(uv))?;
    o.box_faces(tag, mat, s, [1., 3., 2., 4., 0., 0.75], "rf", None)?;
    let p = vec![[1., 2., 3.], [1., 4., 3.], [3., 4., 3.], [3., 2., 3.]];
    o.quad(tag, mat, s, p.clone(), [1., 1., 1.], uv.to_vec(), true)?;
    let mut mixed = uv;
    mixed[3] = [1., 1.];
    o.quad(tag, mat, s, p, [0., 0., 1.], mixed.to_vec(), true)
}
pub(super) fn run(mut r: Reader, mode: u8) -> Result<Vec<u8>> {
    if !crate::fmath::no_fma() {
        return Err(Argument.at(0));
    }
    let parts = if mode == b'R' { field(&mut r)? } else { &[] };
    if parts.len() % 2 != 0 || parts.len() > 512 {
        return Err(Argument.at(0));
    }
    let mut tables = Tables::default();
    let pin = r.array()?;
    let tb = tables.load(field(&mut r)?, &pin)?;
    let doc = records::facd(field(&mut r)?)?;
    let layouts = doc.field("layouts")?.list()?;
    let shells = shell::decode(field(&mut r)?, layouts)?;
    let fm = records::fmat(field(&mut r)?, layouts.len())?;
    crate::streams::end(&r)?;
    let repeat = fm.field("lib")?.field("stone_repeat")?.pair()?;
    let mut w = Writer::default();
    for ((layout, shell), b) in layouts.iter().zip(shells).zip(fm.field("b")?.list()?) {
        let mut o = Out::new(tb, b, repeat)?;
        let (o, segs) = if mode == b'Q' {
            let segs = crate::facade::segments::make_segments(&shell.segs)?;
            probe(&mut o, segs.first().ok_or(RecordShape.at(0))?)?;
            (o, segs)
        } else {
            if mode != b'U' {
                o.element_parts = Some(parts);
            }
            driver::expand(o, layout, &shell)?
        };
        w.section(|w| w.tap(&o))?;
        w.section(|w| w.arrays(&o))?;
        w.section(|w| w.segments(&segs))?;
    }
    Ok(w.0)
}

// C is the raw input to pack. D exercises the production tile reader.
pub(super) fn integrated(mut r: Reader, mode: u8) -> Result<Vec<u8>> {
    let mut tables = Tables::default();
    let pin = r.array()?;
    let tb = tables.load(field(&mut r)?, &pin)?;
    let origin = [
        f64::from_bits(r.u64()?),
        f64::from_bits(r.u64()?),
        f64::from_bits(r.u64()?),
    ];
    if mode == b'D' {
        let opts = crate::tile::Options {
            layout: r.u8()?,
            level: r.u8()?,
            origin: Some(origin),
            no_fac: false,
            limit: 524288,
            max_groups: r.u16()?,
        };
        let root = r.array()?;
        let data = field(&mut r)?;
        crate::streams::end(&r)?;
        return crate::tile::Tile::read(data, &root, opts, &tables)?
            .0
            .finish();
    }
    let inputs = [field(&mut r)?, field(&mut r)?, field(&mut r)?];
    crate::streams::end(&r)?;
    let (meshes, _) = crate::facade::meshes::expand(tb, inputs, origin)?;
    crate::facade::meshes::serialize(&meshes)
}
