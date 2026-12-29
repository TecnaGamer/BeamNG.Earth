//! Map ground-way segments used by walkway panels and bridge pier placement.
use super::*;
type Lines = Vec<(Vec<Point>, f64)>;
/// m of a road's tunnel from its portals that a pier keeps off as off its lanes: the roof is thin there, a pier's foot
/// stood in the Harbor Tunnel's lanes in Baltimore. Deeper in, a pier ends in the soil over the tunnel.
const PORTAL_REACH_M: f64 = 40.0;
/// m either side of a tunnel's lanes: its wall.
const TUBE_WALL_M: f64 = 1.0;

/// The first m metres of p.
fn head(p: &[Point], m: f64) -> Vec<Point> {
    let (mut out, mut at) = (vec![p[0]], 0.0);
    for q in p.windows(2) {
        let l = crate::py_hypot(q[1].0 - q[0].0, q[1].1 - q[0].1);
        if at + l >= m {
            let u = (m - at) / l.max(1e-9);
            out.push(Point(q[0].0 + u * (q[1].0 - q[0].0), q[0].1 + u * (q[1].1 - q[0].1)));
            break;
        }
        out.push(q[1]);
        at += l;
    }
    out
}

fn nearby(py: Python, frame: &Obj, cells: &Obj, b: Bounds, walks: bool) -> PyResult<Lines> {
    let rd = py.import("roads")?;
    let geo = py.import("mapgeom")?;
    let rw = py.import("railways")?;
    let widths = rw.getattr("WALK_CLASSES")?;
    // a motorway's or trunk road's piers keep off the flat verge beyond its carriageway too (railways.PIER_SHOULDER_ON,
    // grading.shoulder)
    let shoulders = if !walks && rw.getattr("PIER_SHOULDER_ON")?.is_truthy()? {
        Some((rw.getattr("PIER_SHOULDER_CLASSES")?, py.import("grading")?))
    } else {
        None
    };
    let mut seen = BTreeSet::new();
    let mut out = vec![];
    for f in cells.try_iter()? {
        let f = f?;
        if f.is_none() || f.len()? == 0 {
            continue;
        }
        let attrs = f.getattr("attrs")?;
        if walks && (!attrs.contains("subtype")? || !attrs.contains("class")?) {
            continue;
        }
        let specs = if walks {
            None
        } else {
            Some(rd.call_method1("road_specs", (&f,))?)
        };
        let boxes = f.call_method1("boxes", (frame,))?;
        let ids = f.getattr("ids")?;
        for i in 0..f.len()? {
            let [x0, y0, x1, y1]: Bounds = boxes.get_item(i)?.extract()?;
            if x1 < b[0] || x0 > b[2] || y1 < b[1] || y0 > b[3] {
                continue;
            }
            let w = if let Some(specs) = &specs {
                let spec = specs.get_item(i)?;
                if spec.is_none() {
                    continue;
                }
                let walk = spec.getattr("walk")?;
                let mut extra: f64 = if rd.call_method1("has_sidewalks", (&spec,))?.is_truthy()?
                    && walk.is_truthy()?
                {
                    walk.extract()?
                } else {
                    0.
                };
                if let Some((classes, grading)) = &shoulders {
                    if classes.contains(spec.getattr("cls")?)? {
                        let s: f64 = grading.call_method1("shoulder", (&spec,))?.extract()?;
                        extra = extra.max(s);
                    }
                }
                spec.getattr("width")?.extract::<f64>()? / 2. + extra
            } else {
                if !attrs.get_item("subtype")?.get_item(i)?.eq("road")? {
                    continue;
                }
                let w =
                    widths.call_method1("get", (attrs.get_item("class")?.get_item(i)?.str()?,))?;
                if w.is_none() {
                    continue;
                }
                w.extract()?
            };
            if !seen.insert(ids.get_item(i)?.str()?.extract::<String>()?) {
                continue;
            }
            for r in rd.call_method1("ground_parts", (&f, i))?.try_iter()? {
                let q = geo.call_method1("enu_xy", (&f, frame, r?))?;
                let x: Vec<f64> = q.get_item(0)?.extract()?;
                let y: Vec<f64> = q.get_item(1)?.extract()?;
                if x.len() >= 2 {
                    out.push((x.into_iter().zip(y).map(|(x, y)| Point(x, y)).collect(), w));
                }
            }
        }
    }
    Ok(out)
}
/// The first PORTAL_REACH_M of every road's tunnel near b from each of its ends, its half width with its wall.
fn portals(py: Python, frame: &Obj, cells: &Obj, b: Bounds) -> PyResult<Lines> {
    let rd = py.import("roads")?;
    let geo = py.import("mapgeom")?;
    let mut seen = BTreeSet::new();
    let mut out = vec![];
    for f in cells.try_iter()? {
        let f = f?;
        if f.is_none() || f.len()? == 0 {
            continue;
        }
        let specs = rd.call_method1("tunnel_specs", (&f,))?;
        let boxes = f.call_method1("boxes", (frame,))?;
        let ids = f.getattr("ids")?;
        for i in 0..f.len()? {
            let [x0, y0, x1, y1]: Bounds = boxes.get_item(i)?.extract()?;
            let spec = specs.get_item(i)?;
            if spec.is_none() || x1 < b[0] || x0 > b[2] || y1 < b[1] || y0 > b[3] {
                continue;
            }
            if !seen.insert(ids.get_item(i)?.str()?.extract::<String>()?) {
                continue;
            }
            let w = spec.getattr("width")?.extract::<f64>()? / 2. + TUBE_WALL_M;
            for r in rd.call_method1("tunnel_parts", (&f, i))?.try_iter()? {
                let q = geo.call_method1("enu_xy", (&f, frame, r?))?;
                let x: Vec<f64> = q.get_item(0)?.extract()?;
                let y: Vec<f64> = q.get_item(1)?.extract()?;
                if x.len() >= 2 {
                    let mut p: Vec<Point> = x.into_iter().zip(y).map(|(x, y)| Point(x, y)).collect();
                    out.push((head(&p, PORTAL_REACH_M), w));
                    p.reverse();
                    out.push((head(&p, PORTAL_REACH_M), w));
                }
            }
        }
    }
    Ok(out)
}
#[pyfunction]
fn rail_walk_ways<'p>(
    py: Python<'p>,
    frame: &Obj,
    cells: &Obj,
    bbox: Bounds,
    reach: f64,
) -> PyResult<List<'p>> {
    PyList::new(
        py,
        nearby(py, frame, cells, expanded(bbox, reach), true)?
            .into_iter()
            .map(|(p, w)| (array(py, &p), w)),
    )
}
#[pyfunction]
fn rail_pier_obstacles<'p>(
    py: Python<'p>,
    frame: &Obj,
    cells: &Obj,
    bbox: Bounds,
    reach: f64,
) -> PyResult<Obj<'p>> {
    let b = expanded(bbox, reach);
    let mut ls = nearby(py, frame, cells, b, false)?;
    ls.extend(
        nearby(py, frame, cells, b, true)?
            .into_iter()
            .map(|(p, w)| (p, w / 2.)),
    );
    ls.extend(portals(py, frame, cells, b)?);
    let (mut a, mut b, mut hw) = (vec![], vec![], vec![]);
    for (p, w) in ls {
        for q in p.windows(2) {
            a.push(q[0]);
            b.push(q[1]);
            hw.push(w);
        }
    }
    Ok((array(py, &a), array(py, &b), hw.into_pyarray(py))
        .into_pyobject(py)?
        .into_any())
}
pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(rail_walk_ways, m)?)?;
    m.add_function(wrap_pyfunction!(rail_pier_obstacles, m)?)
}
