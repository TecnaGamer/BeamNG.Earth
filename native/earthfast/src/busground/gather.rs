//! The rings a Keepout is made of: the bus stations' yards, platforms and roofs, the railway stations' platforms
//! and roofs, and both for the stations near a tile. cls: busstationkeep.Keepout.
use super::*;
use pyo3::exceptions::PyException;

/// Has the ring three corners? (len(r) >= 3)
fn long(r: &Obj<'_>) -> PyResult<bool> {
    Ok(r.len()? >= 3)
}

fn station_rings<'py>(st: &Obj<'py>, out: &mut Vec<Obj<'py>>) -> PyResult<()> {
    let py = st.py();
    let bm = bm(py)?;
    let yard = py.import(intern!(py, "busyard"))?;
    if !st.call_method0(intern!(py, "confident"))?.is_truthy()? {
        return Ok(());
    }
    for r in yard
        .call_method1(intern!(py, "yard_polys"), (st,))?
        .try_iter()?
    {
        out.push(as_float(&r?)?);
    }
    for r in bm
        .call_method1(intern!(py, "_platform_rings"), (st,))?
        .try_iter()?
    {
        out.push(r?);
    }
    for c in st.getattr(intern!(py, "canopies"))?.try_iter()? {
        let r = c?.get_item(intern!(py, "ring"))?;
        if long(&r)? {
            out.push(bm.call_method1(intern!(py, "_ccw"), (r,))?);
        }
    }
    Ok(())
}

fn rail_rings<'py>(st: &Obj<'py>, out: &mut Vec<Obj<'py>>) -> PyResult<()> {
    let py = st.py();
    for p in st.getattr(intern!(py, "platforms"))?.try_iter()? {
        let r = p?.getattr(intern!(py, "ring"))?;
        if long(&r)? {
            out.push(as_float(&r)?);
        }
    }
    for item in st.getattr(intern!(py, "roofs"))?.try_iter()? {
        let (_, r) = two(&item?)?;
        if long(&r)? {
            out.push(as_float(&r)?);
        }
    }
    Ok(())
}

#[pyfunction]
pub(super) fn bus_keep_stations<'py>(cls: &Obj<'py>, stations: &Obj<'py>) -> PyResult<Obj<'py>> {
    let mut rings = Vec::new();
    for st in stations.try_iter()? {
        station_rings(&st?, &mut rings)?;
    }
    cls.call1((PyList::new(cls.py(), rings)?,))
}

#[pyfunction]
pub(super) fn bus_keep_rail_stations<'py>(
    cls: &Obj<'py>,
    stations: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let mut rings = Vec::new();
    for st in stations.try_iter()? {
        rail_rings(&st?, &mut rings)?;
    }
    cls.call1((PyList::new(cls.py(), rings)?,))
}

type Rings<'py> = fn(&Obj<'py>, &mut Vec<Obj<'py>>) -> PyResult<()>;

/// The rings of source's stations near the box, moved into frame. The stations are as laid out once per group: a
/// group laid out again for each road tile was ~2 s of each in Lower Manhattan, 2026-11-11 (stations_near's shared).
/// What was gathered before an error stays in out.
fn near<'py>(
    source: &Bound<'py, PyModule>,
    of: Rings<'py>,
    [md, frame, bounds]: [&Obj<'py>; 3],
    out: &mut Vec<Obj<'py>>,
) -> PyResult<()> {
    let py = source.py();
    if !source.getattr(intern!(py, "ON"))?.is_truthy()? {
        return Ok(());
    }
    let shared = PyDict::new(py);
    shared.set_item(intern!(py, "shared"), true)?;
    let found = source.call_method(
        intern!(py, "stations_near"),
        (md, frame, bounds),
        Some(&shared),
    )?;
    for st in found.try_iter()? {
        let st = st?;
        let mut rings = Vec::new();
        of(&st, &mut rings)?;
        let rings = keep::kept(rings.into_iter().map(Ok))?;
        let mut moved = Vec::with_capacity(rings.len());
        for r in rings {
            let from = frame_of(&st, frame)?;
            moved.push(bs(py)?.call_method1(intern!(py, "to_frame"), (from, frame, r))?);
        }
        out.append(&mut moved);
    }
    Ok(())
}

/// Errors cost the keepout, never the tile: logged under the Python module's name (what is no Exception goes on).
fn excuse(cls: &Obj<'_>, got: PyResult<()>, what: &str) -> PyResult<()> {
    let py = cls.py();
    match got {
        Err(e) if e.is_instance_of::<PyException>(py) => {
            let info = PyDict::new(py);
            info.set_item("exc_info", e.into_value(py))?;
            py.import("logging")?
                .call_method1("getLogger", (cls.getattr("__module__")?,))?
                .call_method("exception", (what,), Some(&info))?;
            Ok(())
        }
        other => other,
    }
}

#[pyfunction]
pub(super) fn bus_keep_near<'py>(
    cls: &Obj<'py>,
    md: &Obj<'py>,
    frame: &Obj<'py>,
    bounds: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cls.py();
    let mut rings = Vec::new();
    if !md.is_none() {
        let at = [md, frame, bounds];
        let bus = near(&bs(py)?, station_rings, at, &mut rings);
        excuse(cls, bus, "bus station keepout")?;
        let rail = py
            .import(intern!(py, "railstations"))
            .and_then(|rs| near(&rs, rail_rings, at, &mut rings));
        excuse(cls, rail, "rail station keepout")?;
    }
    cls.call1((PyList::new(py, rings)?,))
}
