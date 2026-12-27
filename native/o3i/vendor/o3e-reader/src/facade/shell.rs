//! BSHL. Only the soup deltas carry across buildings. High-water indices,
//! u palettes and z palettes restart at mesh, segment and building boundaries.
use super::{extent, number, split, unzig, Stream};
use crate::{
    error::{Code::*, Result},
    fmath,
    streams::vec_for,
    value::Value,
};

pub struct Segment {
    pub n: [f64; 2],
    pub d: f64,
    pub src: Vec<f64>,
}
pub struct Shell {
    pub segs: Vec<Segment>,
    pub rest_wall: Vec<f64>,
    pub rest_roof: Vec<f64>,
}

fn require(s: &Stream<'_>, n: usize) -> Result<()> {
    if n > s.left {
        return Err(ShellCounts.at(0));
    }
    Ok(())
}
fn palette(s: &mut Stream<'_>, n: usize, convert: impl Fn(f64) -> f64) -> Result<Vec<f64>> {
    require(s, n)?;
    let mut values = vec_for(n)?;
    let mut acc = 0.;
    for _ in 0..n {
        acc += unzig(s.take()?);
        values.push(convert(acc));
    }
    Ok(values)
}
fn triangles(codes: &mut Stream<'_>, nt: usize, vertices: &[[f64; 3]]) -> Result<Vec<f64>> {
    let count = extent(nt, 3)?;
    let len = extent(nt, 9)?;
    require(codes, count)?;
    let mut src = vec_for(len)?;
    let mut seen = 0usize;
    for _ in 0..count {
        let code = codes.index()?;
        let i = seen.checked_sub(code).ok_or(ShellCounts.at(0))?;
        src.extend_from_slice(vertices.get(i).ok_or(ShellCounts.at(0))?);
        if code == 0 {
            seen = crate::streams::sum(seen, 1)?;
        }
    }
    if seen != vertices.len() {
        return Err(ShellCounts.at(0));
    }
    Ok(src)
}

pub fn decode(bytes: &[u8], layouts: &[Value]) -> Result<Vec<Shell>> {
    let mut streams = split(bytes, 12, ShellCounts)?;
    let [h, buildings, segments, cd, pu, iu, pz, iz, w, x, y, z] = streams.as_mut_slice() else {
        return Err(ShellCounts.at(0));
    };
    if h.left != 4 {
        return Err(ShellCounts.at(0));
    }
    let nb = h.index()?;
    let q = number(h.take()?) / 1e6;
    let tx = unzig(h.take()?);
    let ty = unzig(h.take()?);
    let rows = extent(nb, 6)?;
    if nb != layouts.len() {
        return Err(RecordMismatch.at(0));
    }
    if q == 0.
        || buildings.left != rows
        || iu.left != w.left
        || iz.left != w.left
        || x.left != y.left
        || x.left != z.left
    {
        return Err(ShellCounts.at(0));
    }
    // Bound aggregate output and scratch before allocating per-mesh buffers.
    if cd.left > 1 << 23
        || segments.left > 3 << 19
        || nb > 1 << 19
        || pu.left > 1 << 22
        || pz.left > 1 << 22
        || iu.left > 1 << 22
        || x.left > 1 << 22
    {
        return Err(Budget.at(0));
    }
    let mut out = vec_for(nb)?;
    let (mut dx, mut dy, mut dz) = (0., 0., 0.);
    for layout in layouts {
        let nseg = buildings.index()?;
        let nz = buildings.index()?;
        let wall = (buildings.index()?, buildings.index()?);
        let roof = (buildings.index()?, buildings.index()?);
        let walls = layout.field("walls")?.list()?;
        let entries = extent(nseg, 3)?;
        if nseg != walls.len() {
            return Err(RecordMismatch.at(0));
        }
        require(segments, entries)?;
        extent(nz, 8)?;
        let z0 = layout.field("floors")?.field("z0")?.num()?;
        let z0q = fmath::js_round(z0 / q);
        let zpal = palette(pz, nz, |a| (a + z0q) * q)?;
        let mut segs = vec_for(nseg)?;
        for item in walls {
            let nv = segments.index()?;
            let nt = segments.index()?;
            let nu = segments.index()?;
            extent(nv, 3)?;
            extent(nu, 8)?;
            require(iu, nv)?;
            let [u0, _] = item.field("u")?.pair()?;
            let upal = palette(pu, nu, |a| a * q + u0)?;
            let plane = item.field("plane")?;
            let n @ [nx, ny] = plane.field("n")?.pair()?;
            let d = plane.field("d")?.num()?;
            let mut vertices = vec_for(nv)?;
            for _ in 0..nv {
                let ui = iu.index()?;
                let zi = iz.index()?;
                let u = *upal.get(ui).ok_or(ShellCounts.at(0))?;
                let height = *zpal.get(zi).ok_or(ShellCounts.at(0))?;
                let ww = unzig(w.take()?) * q;
                vertices.push([
                    nx * d + u * (-ny) + ww * nx,
                    ny * d + u * nx + ww * ny,
                    height,
                ]);
            }
            let src = triangles(cd, nt, &vertices)?;
            segs.push(Segment { n, d, src });
        }
        let mut rest = |(nv, nt)| {
            extent(nv, 3)?;
            require(x, nv)?;
            let mut vertices = vec_for(nv)?;
            for _ in 0..nv {
                dx += unzig(x.take()?);
                dy += unzig(y.take()?);
                dz += unzig(z.take()?);
                vertices.push([dx * q + tx * 128., dy * q + ty * 128., dz * q]);
            }
            triangles(cd, nt, &vertices)
        };
        out.push(Shell {
            segs,
            rest_wall: rest(wall)?,
            rest_roof: rest(roof)?,
        });
    }
    if !streams.iter().all(Stream::done) {
        return Err(ShellCounts.at(0));
    }
    Ok(out)
}
