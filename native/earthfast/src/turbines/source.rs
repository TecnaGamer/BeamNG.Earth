//! Individual OSM generators. Resolve revisions before testing whether a
//! generator is active, then eliminate only explicit or physical duplicates.
use numpy::{PyArray2, PyArrayMethods};
use pyo3::{
    exceptions::{PyKeyError, PyOverflowError, PyTypeError, PyValueError},
    intern,
    prelude::*,
    types::*,
};
use std::collections::HashMap;

type Obj<'py> = Bound<'py, PyAny>;
type Ctx<'py> = Bound<'py, PyModule>;

fn among(value: &Obj<'_>, names: &[&str]) -> PyResult<bool> {
    if value.is_none() {
        return Ok(false);
    }
    for name in names {
        if value.eq(*name)? {
            return Ok(true);
        }
    }
    Ok(false)
}
fn field<'py>(d: &Obj<'py>, key: &str) -> PyResult<Obj<'py>> {
    if let Ok(map) = d.cast_exact::<PyDict>() {
        return Ok(map
            .get_item(key)?
            .unwrap_or_else(|| d.py().None().into_bound(d.py())));
    }
    d.call_method1(intern!(d.py(), "get"), (key,))
}

#[pyfunction]
pub(super) fn wt_active_tags(cx: &Ctx<'_>, tags: &Obj<'_>) -> PyResult<bool> {
    let py = cx.py();
    if !tags.is_instance_of::<PyDict>() || field(tags, "power")?.ne("generator")? {
        return Ok(false);
    }
    let default = |k: &str| tags.call_method1(intern!(py, "get"), (k, ""));
    let source = default("generator:source")?;
    let method = default("generator:method")?;
    if !(source.eq("wind")? || (!source.is_truthy()? && method.eq("wind_turbine")?)) {
        return Ok(false);
    }

    // The same keys recur on every generator. Intern only this closed set.
    let inactive = [
        (intern!(py, "disused"), intern!(py, "disused:power")),
        (intern!(py, "abandoned"), intern!(py, "abandoned:power")),
        (intern!(py, "demolished"), intern!(py, "demolished:power")),
        (
            intern!(py, "construction"),
            intern!(py, "construction:power"),
        ),
        (intern!(py, "proposed"), intern!(py, "proposed:power")),
        (intern!(py, "removed"), intern!(py, "removed:power")),
        (intern!(py, "razed"), intern!(py, "razed:power")),
    ];
    let map = tags.cast_exact::<PyDict>().ok();
    for (key, _) in inactive {
        let value = if let Some(d) = map {
            let Some(v) = d.get_item(key)? else {
                continue;
            };
            v
        } else {
            tags.call_method1(intern!(py, "get"), (key, ""))?
        };
        if among(
            &value.str()?.call_method0(intern!(py, "lower"))?,
            &["yes", "true", "1"],
        )? {
            return Ok(false);
        }
    }
    for (_, prefix) in inactive {
        if tags.contains(prefix)? {
            return Ok(false);
        }
    }
    if field(tags, "end_date")?.is_truthy()? {
        return Ok(false);
    }
    let status = field(tags, "generator:status")?;
    if !status.is_none() {
        for (key, _) in inactive {
            if status.eq(key)? {
                return Ok(false);
            }
        }
        if status.eq("decommissioned")? {
            return Ok(false);
        }
    }
    if field(tags, "type")?.eq("site")? || among(&field(tags, "site")?, &["wind_farm", "windfarm"])?
    {
        return Ok(false);
    }
    Ok(!among(
        &field(tags, "generator:type")?,
        &["wind_farm", "windfarm", "wind_park"],
    )?)
}

fn invalid(py: Python<'_>, e: &PyErr) -> bool {
    e.is_instance_of::<PyKeyError>(py)
        || e.is_instance_of::<PyValueError>(py)
        || e.is_instance_of::<PyTypeError>(py)
        || e.is_instance_of::<PyOverflowError>(py)
}
// Keep unbounded integer IDs and versions through conversion and comparison.
fn integer(v: Obj<'_>) -> PyResult<Obj<'_>> {
    if v.is_exact_instance_of::<PyInt>() {
        Ok(v)
    } else {
        v.py().get_type::<PyInt>().call1((v,))
    }
}
fn version<'py>(e: &Obj<'py>) -> PyResult<Obj<'py>> {
    integer(e.call_method1(intern!(e.py(), "get"), ("version", 0))?)
}
fn coords(e: &Obj<'_>) -> PyResult<(f64, f64)> {
    let read = |name: &str| -> PyResult<f64> {
        let v = e.get_item(name)?;
        if let Ok(f) = v.cast_exact::<PyFloat>() {
            Ok(f.value())
        } else {
            e.py().get_type::<PyFloat>().call1((v,))?.extract()
        }
    };
    Ok((read("lat")?, read("lon")?))
}

#[pyfunction]
pub(super) fn wt_is_wind_turbine(cx: &Ctx<'_>, element: &Obj<'_>) -> PyResult<bool> {
    let py = cx.py();
    if !element.is_instance_of::<PyDict>()
        || !cx
            .call_method1(intern!(py, "_active_tags"), (field(element, "tags")?,))?
            .is_truthy()?
    {
        return Ok(false);
    }
    let detect = || -> PyResult<bool> {
        if integer(element.get_item("id")?)?.le(0)? {
            return Ok(false);
        }
        if field(element, "type")?.eq("way")? {
            return Ok(!cx
                .call_method1(intern!(py, "_way_ring"), (element,))?
                .is_none());
        }
        if field(element, "type")?.ne("node")? {
            return Ok(false);
        }
        let (lat, lon) = coords(element)?;
        Ok(lat.abs() <= 85. && lon.abs() <= 180.)
    };
    match detect() {
        Err(e) if invalid(py, &e) => Ok(false),
        res => res,
    }
}

fn latest<'py>(document: &Obj<'py>) -> PyResult<Bound<'py, PyDict>> {
    let py = document.py();
    let result = PyDict::new(py);
    if !document.is_instance_of::<PyDict>() {
        return Ok(result);
    }
    let elements = document.call_method1(intern!(py, "get"), ("elements", PyTuple::empty(py)))?;
    for entry in elements.try_iter()? {
        let e = entry?;
        if !e.is_instance_of::<PyDict>() || !among(&field(&e, "type")?, &["node", "way"])? {
            continue;
        }
        let update = || -> PyResult<()> {
            let key = (e.get_item("type")?, integer(e.get_item("id")?)?);
            let v = version(&e)?;
            if let Some(previous) = result.get_item(&key)? {
                if !v.gt(version(&previous)?)? {
                    return Ok(());
                }
            }
            result.set_item(key, &e)
        };
        if let Err(e) = update() {
            if !invalid(py, &e) {
                return Err(e);
            }
        }
    }
    Ok(result)
}

struct Generator<'py> {
    item: Obj<'py>,
    name: String,
    id: Obj<'py>,
    version: Obj<'py>,
    lat: f64,
    lon: f64,
}
impl<'py> Generator<'py> {
    fn new(
        cx: &Ctx<'py>,
        kind: &str,
        id: Obj<'py>,
        lat: f64,
        lon: f64,
        element: &Obj<'py>,
    ) -> PyResult<Self> {
        let name = format!("osm:{kind}:{}", id.str()?.to_str()?);
        let tags = cx
            .py()
            .get_type::<PyDict>()
            .call1((element.get_item("tags")?,))?;
        let version = version(element)?;
        let item = cx
            .getattr(intern!(cx.py(), "Turbine"))?
            .call1((&name, lat, lon, tags, &version))?;
        Ok(Self {
            item,
            name,
            id,
            version,
            lat,
            lon,
        })
    }
    fn newer(&self, other: &Self) -> PyResult<bool> {
        Ok(self.version.gt(&other.version)?
            || (self.version.eq(&other.version)? && self.id.lt(&other.id)?))
    }
}

fn tile(x: f64) -> i32 {
    (x * 1000.).floor() as i32
}

fn x_tile(lon: f64) -> i32 {
    tile(lon + 180.).rem_euclid(360000)
}
type Bins = HashMap<(i32, i32), Vec<usize>>;

// A footprint matching either a containing node or a generator within two
// metres refers to that node. Candidate bins wrap at the antimeridian.
fn duplicate(
    cx: &Ctx<'_>,
    ring: &Obj<'_>,
    lat: f64,
    lon: f64,
    bins: &Bins,
    nodes: &[Generator<'_>],
) -> PyResult<bool> {
    let py = cx.py();
    let a = ring.cast::<PyArray2<f64>>()?;
    let mut south = f64::INFINITY;
    let mut west = f64::INFINITY;
    let mut north = f64::NEG_INFINITY;
    let mut east = f64::NEG_INFINITY;
    let reference;
    {
        let ro = a.try_readonly()?;
        let view = ro.as_array();
        // Only _way_ring produces this temporary. Check its contract before indexing.
        if !(4..=512).contains(&view.nrows()) || view.ncols() != 2 {
            return Err(PyValueError::new_err(
                "invalid wind turbine footprint shape",
            ));
        }
        reference = view[[0, 0]];
        for row in view.rows() {
            south = south.min(row[1]);
            north = north.max(row[1]);
            west = west.min(row[0]);
            east = east.max(row[0]);
        }
    }
    if !(south >= -85. && north <= 85. && west >= -181. && east <= 181.) {
        return Err(PyValueError::new_err(
            "invalid wind turbine footprint coordinates",
        ));
    }
    let path = py.import("polygon")?.getattr("Path")?;
    for y in tile(south) - 1..=tile(north) + 1 {
        for x in tile(west + 180.) - 1..=tile(east + 180.) + 1 {
            let Some(list) = bins.get(&(y, x.rem_euclid(360000))) else {
                continue;
            };
            for &i in list {
                let node = &nodes[i];
                let nl = reference + (node.lon - reference + 180.).rem_euclid(360.) - 180.;
                let test = cx
                    .getattr("np")?
                    .call_method1("array", ([[nl, node.lat]],))?;
                if path
                    .call1((ring,))?
                    .call_method1("contains_points", (test,))?
                    .get_item(0)?
                    .is_truthy()?
                {
                    return Ok(true);
                }
                let math = cx.getattr("math")?;
                let rad = math.call_method1("radians", (lat,))?;
                let cos = cx
                    .getattr("dmath")?
                    .call_method1("cos", (rad,))?
                    .extract::<f64>()?;
                let dx = ((node.lon - lon + 180.).rem_euclid(360.) - 180.) * 111320. * cos;
                let dy = (node.lat - lat) * 110540.;
                if math.call_method1("hypot", (dx, dy))?.lt(2)? {
                    return Ok(true);
                }
            }
        }
    }
    Ok(false)
}

fn add_ways<'py>(
    cx: &Ctx<'py>,
    nodes: &mut Vec<Generator<'py>>,
    ways: Vec<Obj<'py>>,
) -> PyResult<()> {
    let py = cx.py();
    let ids = PySet::empty(py)?;
    let mut bins = Bins::new();
    for (i, t) in nodes.iter().enumerate() {
        ids.add(&t.id)?;
        bins.entry((tile(t.lat), x_tile(t.lon)))
            .or_default()
            .push(i);
    }
    'way: for element in ways {
        for n in element
            .call_method1(intern!(py, "get"), ("nodes", PyTuple::empty(py)))?
            .try_iter()?
        {
            if ids.as_any().contains(n?)? {
                continue 'way;
            }
        }
        let answer = cx.call_method1(intern!(py, "_way_ring"), (&element,))?;
        let ring = answer.get_item(0)?;
        let (lat, lon) = answer.get_item(1)?.extract()?;
        if !duplicate(cx, &ring, lat, lon, &bins, nodes)? {
            nodes.push(Generator::new(
                cx,
                "way",
                integer(element.get_item("id")?)?,
                lat,
                lon,
                &element,
            )?);
        }
    }
    Ok(())
}

// Do not round coordinate values. Signed zero and ±180 are geographic aliases.
fn key(x: f64) -> u64 {
    if x == 0. {
        0
    } else {
        x.to_bits()
    }
}
#[pyfunction]
pub(super) fn wt_features_from_document<'py>(
    cx: &Ctx<'py>,
    document: &Obj<'py>,
) -> PyResult<Bound<'py, PyTuple>> {
    let py = cx.py();
    let latest = latest(document)?;
    let mut features = Vec::with_capacity(latest.len());
    let mut ways = Vec::new();
    for (k, e) in latest.iter() {
        if !cx
            .call_method1(intern!(py, "is_wind_turbine"), (&e,))?
            .is_truthy()?
        {
            continue;
        }
        if k.get_item(0)?.eq("node")? {
            let (lat, lon) = coords(&e)?;
            features.push(Generator::new(cx, "node", k.get_item(1)?, lat, lon, &e)?);
        } else {
            ways.push(e);
        }
    }
    drop(latest);
    let n = features.len();
    if !ways.is_empty() {
        add_ways(cx, &mut features, ways)?;
    }
    let mut best = HashMap::with_capacity(features.len());
    for (i, t) in features.iter().enumerate() {
        let pos = (key(t.lat), key(if t.lon == 180. { -180. } else { t.lon }));
        let index = best.entry(pos).or_insert(i);
        // All nodes precede all ways. A way never displaces a node.
        if i != *index && (i < n) == (*index < n) && t.newer(&features[*index])? {
            *index = i;
        }
    }
    #[allow(clippy::disallowed_methods)] // hash order: collected, then sorted by name, unique per element
    let mut ordered: Vec<_> = best.into_values().map(|i| &features[i]).collect();
    ordered.sort_unstable_by(|a, b| a.name.cmp(&b.name));
    PyTuple::new(py, ordered.iter().map(|v| &v.item))
}

#[pyfunction]
pub(super) fn wt_selected_from_document<'py>(
    cx: &Ctx<'py>,
    document: &Obj<'py>,
) -> PyResult<Bound<'py, PyTuple>> {
    let mut selected = Vec::new();
    for item in cx
        .call_method1("features_from_document", (document,))?
        .try_iter()?
    {
        let t = item?;
        if t.getattr("id")?.eq(cx.getattr("SELECTED_OSM_ID")?)? {
            selected.push(t);
        }
    }
    PyTuple::new(cx.py(), selected)
}
