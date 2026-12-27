//! Grid corners are shared during reconstruction only. Emit cells in raster order.
use crate::{
    error::{Code::*, Result},
    geo2::{safe, Mesh},
    names,
    streams::*,
};
pub fn decode(data: &[u8]) -> Result<Vec<(String, Mesh)>> {
    let [head, origin, grid, cells, materials] = split(data)?;
    let mut h = head.expect(4)?;
    let nx = size(h.uvar()?)?;
    let ny = size(h.uvar()?)?;
    let step = h.uvar()?;
    let nn = size(h.uvar()?)?;
    end(&h)?;
    if nx == 0 || ny == 0 || step == 0 || grid.count != 1 || materials.count != nn {
        return Err(Grid.at(0));
    }
    let mut o = origin.expect(2)?;
    let x0 = o.svar()? as f64;
    let y0 = o.svar()? as f64;
    end(&o)?;
    let [shape, runs, res] = split(grid.body)?;
    let mut s = shape.expect(4)?;
    let gx = sum(nx, 1)?;
    let gy = sum(ny, 1)?;
    if s.uvar()? != gx as u64 || s.uvar()? != gy as u64 || s.uvar()? != step {
        return Err(Grid.at(0));
    }
    let nr = size(s.uvar()?)?;
    end(&s)?;
    let n = product(gx, gy)?;
    let mut run = runs.expect(nr)?;
    let mut r = res.expect(n)?;
    let mut cell = cells.expect(product(nx, ny)?)?;
    if n > 1 << 18 {
        return Err(Budget.at(0));
    }
    let names = names::decode(materials.body)?;
    if names.len() != nn {
        return Err(Material.at(0));
    }
    let mut mask = vec_for(n)?;
    for k in 0..nr {
        let len = size(run.uvar()?)?;
        let stop = sum(mask.len(), len)?;
        if stop > n || (len == 0 && k != 0) {
            return Err(Mask.at(k));
        }
        mask.resize(stop, k % 2 == 0);
    }
    end(&run)?;
    if mask.len() != n {
        return Err(Mask.at(nr));
    }
    let mut heights = vec_for(n)?;
    let mut above = filled(gx, 0.)?;
    for _ in 0..gy {
        let (mut left, mut diag) = (0., 0.);
        for up in &mut above {
            let z = safe(r.svar()? as f64 + *up + left - diag)?;
            diag = *up;
            *up = z;
            left = z;
            heights.push(z);
        }
    }
    end(&r)?;
    let mut groups = vec_for(nn)?;
    groups.resize_with(nn, Mesh::default);
    let step = step as f64;
    for j in 0..ny {
        for i in 0..nx {
            let id = size(cell.uvar()?)?;
            if id == 0 {
                continue;
            }
            let m = groups
                .get_mut(id.checked_sub(1).ok_or(Material.at(0))?)
                .ok_or(Material.at(cell.position()))?;
            let a = sum(product(j, gx)?, i)?;
            let d = sum(a, gx)?;
            let corners = [a, sum(a, 1)?, sum(d, 1)?, d];
            if !corners.iter().all(|&k| mask.get(k) == Some(&true)) {
                continue;
            }
            let q = m.p.len() as u32;
            m.p.try_reserve(4).map_err(|_| Allocation.at(a))?;
            m.t.try_reserve(2).map_err(|_| Allocation.at(a))?;
            let right = sum(i, 1)?;
            let top = sum(j, 1)?;
            for (k, (x, y)) in corners
                .into_iter()
                .zip([(i, j), (right, j), (right, top), (i, top)])
            {
                m.p.push([
                    safe(x0 + x as f64 * step)?,
                    safe(y0 + y as f64 * step)?,
                    *heights.get(k).ok_or(Grid.at(k))?,
                ]);
            }
            let offset = |i| q.checked_add(i).ok_or(Grid.at(a));
            m.t.push([q, offset(1)?, offset(2)?]);
            m.t.push([q, offset(2)?, offset(3)?]);
        }
    }
    end(&cell)?;
    let mut out = vec_for(nn)?;
    for (name, m) in names.into_iter().zip(groups) {
        if !m.t.is_empty() {
            out.push((name, m));
        }
    }
    Ok(out)
}
