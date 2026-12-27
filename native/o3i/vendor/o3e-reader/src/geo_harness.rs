//! Diagnostic frames only. No tile ABI or facade handling here.
use crate::{
    bytes::Reader,
    container,
    error::{Code::*, Result},
    geo2, hgrd, names,
    pack::{self, Index},
    streams::*,
};

struct Dump {
    bytes: Vec<u8>,
    enabled: bool,
}
impl Dump {
    fn field(&mut self, len: usize) -> Result<()> {
        let n = sum(4, len)?;
        if sum(self.bytes.len(), n)? > container::MAX_OBJECT {
            return Err(Budget.at(0));
        }
        self.bytes.try_reserve(n).map_err(|_| Allocation.at(0))?;
        self.bytes.extend_from_slice(&(len as u32).to_le_bytes());
        Ok(())
    }
    fn mesh(&mut self, name: &str, m: &geo2::Mesh, q: u64, u: u64) -> Result<()> {
        let gpu = pack::geometry(m, q, u)?;
        if !self.enabled {
            std::hint::black_box(gpu);
            return Ok(());
        }
        self.field(name.len())?;
        self.bytes.extend_from_slice(name.as_bytes());
        macro_rules! rows {
            ($rows:expr) => {{
                let rows = $rows;
                self.field(std::mem::size_of_val(rows))?;
                for row in rows {
                    for x in row {
                        self.bytes.extend_from_slice(&x.to_le_bytes());
                    }
                }
            }};
        }
        let [x, y, z] = gpu.lo;
        rows!(&[[x, y, z, gpu.step, gpu.error]]);
        rows!(m.p.as_slice());
        rows!(m.n.as_deref().unwrap_or_default());
        rows!(m.uv.as_deref().unwrap_or_default());
        rows!(m.t.as_slice());
        rows!(gpu.pos.as_slice());
        rows!(gpu.nrm.as_deref().unwrap_or_default());
        rows!(gpu.uv.as_deref().unwrap_or_default());
        match gpu.index {
            Index::Short(t) => rows!(t.as_slice()),
            Index::Long(t) => rows!(t.as_slice()),
        }
        Ok(())
    }
    fn geo(&mut self, b: &[u8], materials: Option<&[u8]>) -> Result<()> {
        let g = geo2::decode(b)?;
        let names = materials.map(names::decode).transpose()?;
        if names.as_ref().is_some_and(|a| a.len() != g.meshes.len()) {
            return Err(Material.at(0));
        }
        for (i, m) in g.meshes.iter().enumerate() {
            let name = names
                .as_ref()
                .and_then(|a| a.get(i))
                .map_or("", String::as_str);
            self.mesh(name, m, g.q_um, g.uv_units)?;
        }
        Ok(())
    }
    fn grid(&mut self, b: &[u8]) -> Result<()> {
        for (name, m) in hgrd::decode(b)? {
            self.mesh(&name, &m, 1000, 1)?;
        }
        Ok(())
    }
}
pub fn run(input: &[u8], enabled: bool) -> Result<Vec<u8>> {
    let mut r = Reader::new(input);
    let tag = r.array::<4>()?;
    let mut out = Dump {
        bytes: Vec::new(),
        enabled,
    };
    match &tag {
        // Test parser refusals directly, before the defensive checks in pack.
        b"RAW2" => {
            geo2::decode(r.take(r.remaining())?)?;
        }
        b"GEO2" => out.geo(r.take(r.remaining())?, None)?,
        b"HGRD" => out.grid(r.take(r.remaining())?)?,
        b"GMAT" => {
            for name in names::decode(r.take(r.remaining())?)? {
                out.field(name.len())?;
                out.bytes.extend_from_slice(name.as_bytes());
            }
        }
        b"TILE" => {
            let root = r.array()?;
            let obj = container::read(r.take(r.remaining())?, &root)?;
            let get = |t: &[u8; 4]| {
                obj.chunks
                    .iter()
                    .find(|c| &c.tag == t)
                    .and_then(|c| c.payload)
            };
            if let Some(b) = get(b"GEO2") {
                out.geo(b, Some(get(b"GMAT").ok_or(Material.at(0))?))?;
            }
            if let Some(b) = get(b"HGRD") {
                out.grid(b)?;
            }
        }
        _ => return Err(Argument.at(0)),
    }
    Ok(out.bytes)
}
