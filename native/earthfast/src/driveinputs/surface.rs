use super::ford::{Hit, Line};
use pyo3::{
    exceptions::{PyException, PyValueError},
    intern,
    prelude::*,
    types::{PyDict, PyList, PySet, PySlice},
    IntoPyObjectExt,
};

type Obj<'py> = Bound<'py, PyAny>;
type Ctx<'py> = Bound<'py, PyModule>;

#[pyfunction]
pub(super) fn df_settings<'py>(cx: &Ctx<'py>) -> PyResult<Bound<'py, PyList>> {
    let py = cx.py();
    let env = cx.getattr("os")?.getattr("environ")?;
    let mut set = [false; 7];
    for (i, key) in cx.getattr("SWITCHES")?.try_iter()?.take(7).enumerate() {
        let raw = env
            .call_method1("get", (key?, "off"))?
            .call_method0("strip")?
            .call_method0("lower")?;
        set[i] = matches!(
            raw.extract::<String>()?.as_str(),
            "on" | "1" | "true" | "yes"
        );
    }
    let out = PyList::new(py, set)?;
    out.append(set[0] || set[1] || set[3] || set[5])?;
    out.append(set[0] || set[3] || set[4])?;
    Ok(out)
}

#[pyfunction]
pub(super) fn df_identity<'py>(cx: &Ctx<'py>, md: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let shards = cx.getattr(intern!(py, "SHARDS"))?.is_truthy()?;
    if !shards && !cx.getattr(intern!(py, "COUNTRY"))?.is_truthy()? {
        return Ok(py.None().into_bound(py));
    }
    let tags = if shards {
        PyModule::import(py, "builtins")?
            .getattr("getattr")?
            .call1((md, "drive_tags", py.None()))?
    } else {
        py.None().into_bound(py)
    };
    let border = if cx.getattr(intern!(py, "COUNTRY"))?.is_truthy()? {
        PyModule::import(py, "countrybounds")?.call_method0("signature")?
    } else {
        py.None().into_bound(py)
    };
    let version = cx.getattr("VERSION")?;
    let known = if tags.is_none() {
        tags
    } else {
        tags.call_method0("known")?
    };
    (version, known, border).into_bound_py_any(py)
}

pub(super) fn get<'py>(map: &Obj<'py>, key: impl IntoPyObject<'py>) -> PyResult<Obj<'py>> {
    if let Ok(d) = map.cast_exact::<PyDict>() {
        return Ok(d
            .get_item(key)?
            .unwrap_or_else(|| map.py().None().into_bound(map.py())));
    }
    map.call_method1(intern!(map.py(), "get"), (key,))
}
fn attr<'py>(f: &Obj<'py>, key: impl IntoPyObject<'py>) -> PyResult<Obj<'py>> {
    get(&f.getattr(intern!(f.py(), "attrs"))?, key)
}
#[pyfunction]
pub(super) fn df_rough_resolve<'py>(
    cx: &Ctx<'py>,
    feats: &Obj<'py>,
    i: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    let smooth = cx.getattr(intern!(py, "SMOOTH_GAIN"))?;
    let track = cx.getattr(intern!(py, "TRACK_GAIN"))?;
    for (key, tab, rank) in [
        (
            intern!(py, "osm_smoothness"),
            smooth,
            intern!(py, "S1:smoothness"),
        ),
        (
            intern!(py, "osm_tracktype"),
            track,
            intern!(py, "S1:tracktype"),
        ),
    ] {
        let col = attr(feats, key)?;
        if !col.is_none() && !col.get_item(i)?.is_none() {
            let word = normalized(col.get_item(i)?, false)?;
            let gain = get(&tab, word)?;
            if !gain.is_none() {
                return (gain, rank, 3).into_bound_py_any(py);
            }
        }
    }
    let surface = || -> PyResult<Obj<'py>> {
        let roads = PyModule::import(py, intern!(py, "roads"))?;
        let val = roads
            .call_method1(intern!(py, "_map_surface_values"), (feats,))?
            .get_item(i)?;
        if val.is_none() {
            return Ok(val);
        }
        get(
            &cx.getattr(intern!(py, "SURFACE_GAIN"))?,
            roads.call_method1(intern!(py, "surface_token"), (val,))?,
        )
    };
    match surface() {
        Ok(gain) if !gain.is_none() => {
            let src = attr(feats, intern!(py, "surface_src"))?;
            let rank = if !src.is_none() && src.get_item(i)?.is_truthy()? {
                src.get_item(i)?.str()?
            } else {
                intern!(py, "S1:surface").clone()
            };
            let confidence = if rank.call_method1("startswith", ("S3",))?.is_truthy()? {
                2
            } else {
                3
            };
            return (gain, rank, confidence).into_bound_py_any(py);
        }
        Err(e) if !e.is_instance_of::<PyException>(py) => return Err(e),
        _ => {}
    }
    let col = attr(feats, intern!(py, "class"))?;
    let key = if col.is_none() {
        intern!(py, "").clone()
    } else {
        col.get_item(i)?.str()?
    };
    let table = cx.getattr(intern!(py, "CLASS_GAIN"))?;
    if table.contains(&key)? {
        (table.get_item(key)?, "S4:class", 1).into_bound_py_any(py)
    } else {
        (cx.getattr(intern!(py, "DEFAULT_GAIN"))?, "S5:default", 0).into_bound_py_any(py)
    }
}
#[pyfunction]
pub(super) fn df_rough_gain<'py>(
    cx: &Ctx<'py>,
    feats: &Obj<'py>,
    i: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = cx.py();
    if !cx.getattr(intern!(py, "UNPAVED"))?.is_truthy()? {
        return Ok(py.None().into_bound(py));
    }
    cx.call_method1(intern!(py, "rough_resolve"), (feats, i))?
        .get_item(0)
}

fn first(np: &Ctx<'_>, v: &Obj<'_>) -> PyResult<f64> {
    np.call_method1("asarray", (v,))?.get_item(0)?.extract()
}
fn elevation<'py>(
    np: &Ctx<'py>,
    source: &Obj<'py>,
    lat: &Obj<'py>,
    lon: &Obj<'py>,
) -> PyResult<f64> {
    let ret = source.call1((lat, lon))?;
    np.call_method1("asarray", (ret, np.getattr("float64")?))?
        .call_method1("reshape", (-1,))?
        .get_item(0)?
        .extract()
}
fn project<'py>(frame: &Obj<'py>, a: &Obj<'py>, b: &Obj<'py>) -> PyResult<(Obj<'py>, Obj<'py>)> {
    let v = frame.call_method1("geodetic_to_enu", (a, b, 0.0))?;
    Ok((v.get_item(0)?, v.get_item(1)?))
}

fn road_lines<'py>(
    np: &Ctx<'py>,
    frame: &Obj<'py>,
    roads: &Ctx<'py>,
    f: &Obj<'py>,
    out: &mut Vec<Line>,
) -> PyResult<()> {
    let sub = attr(f, intern!(np.py(), "subtype"))?;
    let specs = roads.call_method1("road_specs", (f,))?;
    let py = np.py();
    let all = PySlice::full(py);
    for i in 0..f.len()? {
        if specs.get_item(i)?.is_none() || (!sub.is_none() && !sub.get_item(i)?.str()?.eq("road")) {
            continue;
        }
        for part in roads.call_method1("ground_parts", (f, i))?.try_iter()? {
            let part = part?;
            let (east, north) = project(
                frame,
                &part.get_item((&all, 1))?,
                &part.get_item((&all, 0))?,
            )?;
            let a = np.call_method1("asarray", (east,))?;
            let b = np.call_method1("asarray", (north,))?;
            let xy = np.getattr("c_")?.get_item((a, b))?;
            let half = specs.get_item(i)?.getattr("width")?.div(2)?.extract()?;
            out.push(Line {
                points: xy.call_method0("tolist")?.extract()?,
                half,
            });
        }
    }
    Ok(())
}
fn gather<'py>(
    md: &Obj<'py>,
    frame: &Obj<'py>,
    x: &Obj<'py>,
    y: &Obj<'py>,
    cx: &Ctx<'py>,
    np: &Ctx<'py>,
    calm: &Ctx<'py>,
) -> PyResult<(Obj<'py>, Vec<Line>)> {
    let py = cx.py();
    let tags = PyModule::import(py, "drivetags")?;
    let cells = PyModule::import(py, "mapcells")?;
    let data = PyModule::import(py, "mapdata")?;
    let roads = PyModule::import(py, "roads")?;
    let tag = tags.call_method1("of", (md,))?;
    let reach = cx.getattr("FORD_REACH_M")?;
    let a = frame.call_method1("enu_to_geodetic", (x.sub(&reach)?, y.sub(&reach)?, 0.))?;
    let b = frame.call_method1("enu_to_geodetic", (x.add(&reach)?, y.add(&reach)?, 0.))?;
    let float = PyModule::import(py, "builtins")?.getattr("float")?;
    let scalar = |o: &Obj<'py>, i: usize| float.call1((o.get_item(i)?,))?.extract::<f64>();
    let (la0, la1, lo0, lo1) = (
        scalar(&a, 0)?,
        scalar(&b, 0)?,
        scalar(&a, 1)?,
        scalar(&b, 1)?,
    );
    let points = PyList::empty(py);
    if !tag.is_none() {
        let nodes = tag.call_method1("nodes", (la0, lo0, la1, lo1))?;
        if nodes.is_truthy()? {
            for row in nodes.try_iter()? {
                let row = row?;
                let value = row
                    .get_item(3)?
                    .call_method1("get", ("ford", ""))?
                    .str()?
                    .call_method0("lower")?;
                if calm.getattr("FORDS")?.contains(value)? {
                    let lat = np.call_method1("array", (PyList::new(py, [row.get_item(2)?])?,))?;
                    let lon = np.call_method1("array", (PyList::new(py, [row.get_item(1)?])?,))?;
                    let (e, n) = project(frame, &lat, &lon)?;
                    points.append((first(np, &e)?, first(np, &n)?, calm.getattr("FORD_TOP_M")?))?;
                }
            }
        }
    }
    let kw = PyDict::new(py);
    kw.set_item("max_cells", 256)?;
    let keys = match cells.call_method(
        "cells_for_bbox",
        (la0.min(la1), lo0.min(lo1), la0.max(la1), lo0.max(lo1)),
        Some(&kw),
    ) {
        Ok(k) => k,
        Err(e) if e.is_instance_of::<PyValueError>(py) => PyList::empty(py).into_any(),
        Err(e) => return Err(e),
    };
    let mut lines = Vec::new();
    for k in keys.try_iter()? {
        let k = k?;
        if !md
            .call_method1("has", (data.call_method1("_key", (&k,))?, "roads"))?
            .is_truthy()?
        {
            continue;
        }
        let kw = PyDict::new(py);
        kw.set_item("layers", ("roads",))?;
        let f = md
            .call_method("cell", (k,), Some(&kw))?
            .getattr("layers")?
            .call_method1("get", ("roads",))?;
        if f.is_none() || f.len()? == 0 {
            continue;
        }
        for row in calm
            .call_method1("ford_ways", (frame, &f))?
            .call_method0("tolist")?
            .try_iter()?
        {
            let row = row?;
            points.append((row.get_item(0)?, row.get_item(1)?, row.get_item(4)?))?;
        }
        road_lines(np, frame, &roads, &f, &mut lines)?;
    }
    let builtins = PyModule::import(py, "builtins")?;
    Ok((
        builtins.call_method1("sorted", (builtins.call_method1("set", (points,))?,))?,
        lines,
    ))
}

#[pyfunction]
pub(super) fn df_ford_rivers<'py>(
    cx: &Ctx<'py>,
    md: &Obj<'py>,
    frame: &Obj<'py>,
    x: &Obj<'py>,
    y: &Obj<'py>,
    ground: &Obj<'py>,
    raw: &Obj<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let py = cx.py();
    let out = PyList::empty(py);
    if !cx.getattr("UNPAVED")?.is_truthy()? || md.is_none() {
        return Ok(out);
    }
    let np = PyModule::import(py, "numpy")?;
    let calm = PyModule::import(py, "calming")?;
    let river = PyModule::import(py, "riverlines")?;
    let (points, lines) = gather(md, frame, x, y, cx, &np, &calm)?;
    let seen = PySet::empty(py)?;
    let round = PyModule::import(py, "builtins")?.getattr("round")?;
    let array = |v: f64| np.call_method1("array", (PyList::new(py, [v])?,));
    for point in points.try_iter()? {
        let (x, y, top) = point?.extract::<(f64, f64, f64)>()?;
        let key = (round.call1((x, 1))?, round.call1((y, 1))?).into_pyobject(py)?;
        if seen.contains(&key)? || lines.is_empty() {
            continue;
        }
        seen.add(key)?;
        let mut nearest: Option<Hit> = None;
        for road in &lines {
            let hit = road.closest(x, y).ok_or_else(|| {
                PyValueError::new_err("attempt to get argmin of an empty sequence")
            })?;
            if nearest.as_ref().is_none_or(|b| hit.distance < b.distance) {
                nearest = Some(hit)
            }
        }
        let Some(hit) = nearest else { continue };
        if hit.distance > 3.0 {
            continue;
        }
        let [x, y] = hit.center;
        let geo = frame.call_method1("enu_to_geodetic", (array(x)?, array(y)?, 0.0))?;
        let la = geo.get_item(0)?;
        let lo = geo.get_item(1)?;
        let zg = elevation(&np, ground, &la, &lo)?;
        let zr = elevation(&np, raw, &la, &lo)?;
        if !zg.is_finite() || (zg - zr).abs() < 1e-6 {
            continue;
        }
        let height = zg + calm.getattr("FORD_WATER_M")?.extract::<f64>()?;
        let level = first(
            &np,
            &frame
                .call_method1("geodetic_to_enu", (la, lo, array(height)?))?
                .get_item(2)?,
        )?;
        let width = top + 1.2 * calm.getattr("FORD_RAMP_M")?.extract::<f64>()?;
        let reach = hit.half + cx.getattr("FORD_SIDE_M")?.extract::<f64>()?;
        let dx = -hit.axis[1] * reach;
        let dy = hit.axis[0] * reach;
        // Match the original NumPy scalar rounding before formatting the river ID.
        let number = |v: f64| {
            round
                .call1((np.call_method1("float64", (v * 10.,))?,))?
                .str()?
                .extract::<String>()
        };
        let name = format!("ford_{}_{}", number(x)?, number(y)?);
        let depth = cx.getattr("FORD_RIVER_DEPTH_M")?;
        out.append(river.call_method1(
            "River",
            (
                name,
                "stream",
                0.2,
                (
                    (x - dx, y - dy, level, width, &depth),
                    (x + dx, y + dy, level, width, &depth),
                ),
            ),
        )?)?;
    }
    Ok(out)
}

// Already normalized ASCII tags dominate both grade and lamp lookup. Leave
// whitespace and Unicode rules to the host when the input is not canonical.
pub(super) fn normalized<'py>(value: Obj<'py>, spaces: bool) -> PyResult<Obj<'py>> {
    let py = value.py();
    if let Ok(v) = value.cast_exact::<pyo3::types::PyString>() {
        if v.to_str().is_ok_and(|s| {
            s.bytes()
                .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || matches!(b, b'_' | b'-'))
        }) {
            return Ok(value);
        }
    }
    let s = value
        .str()?
        .call_method0(intern!(py, "strip"))?
        .call_method0(intern!(py, "lower"))?;
    if spaces {
        s.call_method1(intern!(py, "replace"), (" ", "_"))
    } else {
        Ok(s)
    }
}
