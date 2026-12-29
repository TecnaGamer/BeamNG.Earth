//! 3D map labels. Stream layers one cell at a time and call the existing
//! street point kernel directly. Python retains its Unicode and regex rules.
mod core;
use crate::{roadnet::pyfloat::py_round, streetlabels};
use core::View;
use numpy::{IntoPyArray, PyArray1, PyReadonlyArray1, PyReadonlyArray2};
use pyo3::{
    exceptions::PyValueError,
    intern,
    prelude::*,
    types::{PyDict, PyFloat, PyList, PySet, PyString, PyTuple},
};
use std::collections::HashMap;
type Obj<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;
type Dict<'py> = Bound<'py, PyDict>;

fn get<'py>(d: &Dict<'py>, key: &str) -> PyResult<Obj<'py>> {
    Ok(d.get_item(key)?
        .unwrap_or_else(|| d.py().None().into_bound(d.py())))
}
fn clean<'py>(text: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = text.py();
    let value = text.str()?;
    // Already-normalized ASCII labels need neither the word list nor
    // another copy. CPython also treats U+001C through U+001F as spaces.
    if let Ok(s) = value.to_str() {
        if s.is_ascii()
            && !s.starts_with(' ')
            && !s.ends_with(' ')
            && !s.contains("  ")
            && !s.bytes().any(|b| matches!(b, 9..=13 | 28..=31))
        {
            return Ok(value.into_any());
        }
    }
    let words = value.call_method0(intern!(py, "split"))?;
    intern!(py, " ").call_method1(intern!(py, "join"), (words,))
}
fn normalized(text: &Obj<'_>) -> PyResult<String> {
    let lower = text.str()?.call_method0(intern!(text.py(), "lower"))?;
    Ok(lower
        .extract::<&str>()?
        .chars()
        .filter(char::is_ascii_alphanumeric)
        .collect())
}

fn text<'py>(column: &Obj<'py>, i: usize) -> PyResult<Bound<'py, PyString>> {
    if column.is_none() {
        Ok(PyString::new(column.py(), ""))
    } else {
        column.get_item(i)?.str()
    }
}
fn poi_group(cat: &Obj<'_>) -> PyResult<Option<(&'static str, f64)>> {
    if !cat.is_truthy()? {
        return Ok(None);
    }
    let value = cat.str()?;
    let s = value.to_str()?;
    if !s.is_ascii() || s.bytes().any(|b| b.is_ascii_uppercase()) {
        return Ok(core::poi(
            value
                .call_method0(intern!(cat.py(), "lower"))?
                .extract::<&str>()?,
        ));
    }
    Ok(core::poi(s))
}

/// A label's text in capitals, as the map draws streets and maplabels.py's
/// CAPS_KINDS: here and not in the mod, whose Lua knows the capitals of ASCII
/// letters only ("CURAçAO"). A letter and its combining mark are made one
/// where Unicode has the pair (the game's text drawing does not put them
/// together), and Georgian stays as it is: it is written without capitals
/// (Unicode gives the headline forms, U+1C90, that few fonts have).
fn capitals<'py>(text: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = text.py();
    let value = text.cast::<PyString>()?;
    let upper = match value.to_str() {
        Ok(s) if s.is_ascii() => {
            return Ok(PyString::new(py, &s.to_ascii_uppercase()).into_any());
        }
        Ok(s) if !s.chars().any(georgian) => value.call_method0(intern!(py, "upper"))?,
        _ => {
            let letters = PyList::empty(py);
            for c in value.try_iter()? {
                let c = c?;
                if c.extract::<char>().is_ok_and(georgian) {
                    letters.append(c)?;
                } else {
                    letters.append(c.call_method0(intern!(py, "upper"))?)?;
                }
            }
            PyString::new(py, "").call_method1(intern!(py, "join"), (letters,))?
        }
    };
    py.import(intern!(py, "unicodedata"))?
        .call_method1(intern!(py, "normalize"), ("NFC", upper))
}
fn georgian(c: char) -> bool {
    ('\u{10d0}'..='\u{10ff}').contains(&c)
}

fn street_text<'py>(name: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = name.py();
    let words = name.str()?.call_method0(intern!(py, "split"))?;
    let words = words.cast::<PyList>()?;
    let n = words.len();
    if n > 1 {
        let first = words.get_item(0)?.call_method0(intern!(py, "lower"))?;
        if let Some(w) = core::direction(first.extract::<&str>()?) {
            words.set_item(0, w)?;
        }
        let last = words.get_item(n - 1)?.call_method0(intern!(py, "lower"))?;
        let s = last.extract::<&str>()?;
        if let Some(w) = core::abbrev(s) {
            words.set_item(n - 1, w)?;
        } else if n > 2 {
            if let Some(w) = core::direction(s) {
                words.set_item(n - 1, w)?;
            }
        }
    }
    capitals(&intern!(py, " ").call_method1(intern!(py, "join"), (words,))?)
}

fn spacing(py: Python<'_>, zoom: f64) -> PyResult<f64> {
    // Keep Python's float power operation for fractional zoom. Even the
    // last bit can affect labels exactly at the separation threshold.
    let scale = PyFloat::new(py, 2.)
        .pow(15. - zoom, py.None())?
        .extract::<f64>()?;
    Ok((450. * scale).max(120.))
}

#[pyclass(frozen, module = "earthfast")]
struct MapLabels;
#[pymethods]
impl MapLabels {
    #[classattr]
    const WORLD_RADIUS_MAX_M: f64 = core::WORLD_RADIUS;
    #[classattr]
    const TOWN_SAME_M: f64 = core::TOWN_SAME;
    #[classattr]
    const TOWN_MIN_Z_DEFAULT: f64 = core::TOWN_DEFAULT;
    #[classattr]
    const STREET_MIN_Z: f64 = core::STREET_MIN;
    #[classattr]
    const STREET_RADIUS_M: f64 = core::STREET_RADIUS;
    #[classattr]
    const POI_MIN_Z: f64 = core::POI_MIN;
    #[classattr]
    const POI_RADIUS_M: f64 = core::POI_RADIUS;
    #[classattr]
    const POI_MAX: usize = core::POI_MAX;
    #[classattr]
    const POI_MIN_CONFIDENCE: f64 = core::CONFIDENCE;
    #[classattr]
    const HOOD_MIN_Z: f64 = core::HOOD_MIN;
    #[classattr]
    const HOOD_RADIUS_M: f64 = core::HOOD_RADIUS;

    #[staticmethod]
    fn tables(py: Python<'_>) -> PyResult<Bound<'_, PyTuple>> {
        let town = PyDict::new(py);
        for &(key, z) in core::TOWNS {
            town.set_item(key, z)?;
        }
        let street = PyDict::new(py);
        let street_rank = PyDict::new(py);
        for &(key, z, r) in core::STREETS {
            street.set_item(key, z)?;
            street_rank.set_item(key, r)?;
        }
        let hood = PyDict::new(py);
        let hood_rank = PyDict::new(py);
        for &(key, z, r) in core::HOODS {
            hood.set_item(key, z)?;
            hood_rank.set_item(key, r)?;
        }
        let exact = PyDict::new(py);
        let rank = PyDict::new(py);
        for &(key, r, values) in core::POI {
            exact.set_item(key, PySet::new(py, values.iter().copied())?)?;
            if r.fract() == 0. {
                rank.set_item(key, r as i32)?;
            } else {
                rank.set_item(key, r)?;
            }
        }
        let suffix = PyTuple::new(py, core::SUFFIX.iter().copied())?;
        (
            town,
            street,
            street_rank,
            hood,
            hood_rank,
            exact,
            suffix,
            rank,
        )
            .into_pyobject(py)
    }

    #[staticmethod]
    fn clean<'py>(text: &Obj<'py>) -> PyResult<Obj<'py>> {
        clean(text)
    }
    #[staticmethod]
    fn capitals<'py>(text: &Obj<'py>) -> PyResult<Obj<'py>> {
        capitals(text)
    }
    #[staticmethod]
    fn street_text<'py>(name: &Obj<'py>) -> PyResult<Obj<'py>> {
        street_text(name)
    }
    #[staticmethod]
    fn street_spacing(py: Python<'_>, zoom: f64) -> PyResult<f64> {
        spacing(py, zoom)
    }
    #[staticmethod]
    fn poi_group(category: &Obj<'_>) -> PyResult<Option<&'static str>> {
        Ok(poi_group(category)?.map(|(g, _)| g))
    }

    #[staticmethod]
    fn bounds(lat: f64, lon: f64, radius: f64) -> (f64, f64, f64, f64) {
        View::new(lat, lon).bounds(radius)
    }

    #[staticmethod]
    fn distances<'py>(
        py: Python<'py>,
        lat: f64,
        lon: f64,
        lats: PyReadonlyArray1<'py, f64>,
        lons: PyReadonlyArray1<'py, f64>,
    ) -> PyResult<Bound<'py, PyArray1<f64>>> {
        let view = View::new(lat, lon);
        let (a, b) = (lats.as_array(), lons.as_array());
        if a.len() != b.len() {
            return Err(PyValueError::new_err("coordinate lengths differ"));
        }
        let d = py.detach(|| {
            a.iter()
                .zip(b.iter())
                .map(|(&y, &x)| view.distance(y, x))
                .collect::<Vec<_>>()
        });
        Ok(d.into_pyarray(py))
    }

    #[staticmethod]
    fn world<'py>(
        w: &Dict<'py>,
        lat: f64,
        lon: f64,
        zoom: f64,
        radius: f64,
    ) -> PyResult<List<'py>> {
        let py = w.py();
        let view = View::new(lat, lon);
        let radius = radius.clamp(f64::NEG_INFINITY, core::WORLD_RADIUS);
        let rows = get(w, "rows")?;
        let lat = get(w, "lat")?.extract::<PyReadonlyArray1<f64>>()?;
        let lon = get(w, "lon")?.extract::<PyReadonlyArray1<f64>>()?;
        let min = get(w, "minz")?.extract::<PyReadonlyArray1<f64>>()?;
        let max = get(w, "maxz")?.extract::<PyReadonlyArray1<f64>>()?;
        let (y, x, lo, hi) = (
            lat.as_array(),
            lon.as_array(),
            min.as_array(),
            max.as_array(),
        );
        if y.len() != x.len() || y.len() != lo.len() || y.len() != hi.len() {
            return Err(PyValueError::new_err("inconsistent world label columns"));
        }
        let visible = py.detach(|| {
            (0..y.len())
                .filter(|&i| {
                    lo[i] <= zoom + 1. && hi[i] >= zoom - 1. && view.distance(y[i], x[i]) <= radius
                })
                .collect::<Vec<_>>()
        });
        let out = PyList::empty(py);
        for i in visible {
            let source = rows.get_item(i)?;
            let source = source.cast::<PyList>()?;
            let row = source.get_slice(0, source.len());
            row.append(py.None())?;
            row.set_item(1, clean(&row.get_item(1)?)?)?;
            out.append(row)?;
        }
        Ok(out)
    }

    #[staticmethod]
    fn towns<'py>(towns: &Obj<'py>, world: &Obj<'py>) -> PyResult<List<'py>> {
        let py = towns.py();
        let mut cities = HashMap::<String, Vec<(f64, f64)>>::new();
        for row in world.try_iter()? {
            let row = row?;
            if row.get_item(0)?.eq("city")? {
                cities
                    .entry(normalized(&row.get_item(1)?)?)
                    .or_default()
                    .push((row.get_item(2)?.extract()?, row.get_item(3)?.extract()?));
            }
        }
        let out = PyList::empty(py);
        for t in towns.try_iter()? {
            let t = t?;
            let (name, lat, lon, cls, pop) = (
                t.get_item(0)?,
                t.get_item(1)?,
                t.get_item(2)?,
                t.get_item(3)?,
                t.get_item(4)?,
            );
            if let Some(existing) = cities.get(&normalized(&name)?) {
                if core::same_town(lat.extract()?, lon.extract()?, existing) {
                    continue;
                }
            }
            let pop = if pop.is_truthy()? {
                py.get_type::<PyFloat>().call1((pop,))?.extract::<f64>()?
            } else {
                0.
            };
            let named = cls.is_truthy()?;
            let (z, rank) = core::town(cls.extract::<&str>().unwrap_or_default(), pop);
            let row = PyList::empty(py);
            row.append(if named { "town" } else { "district" })?;
            row.append(clean(&name)?)?;
            row.append(lat.call_method1(intern!(py, "__round__"), (5,))?)?;
            row.append(lon.call_method1(intern!(py, "__round__"), (5,))?)?;
            row.append(py_round(z, 2))?;
            row.append(99)?;
            row.append(py_round(rank, 2))?;
            if named {
                row.append(cls)?;
            } else {
                row.append("")?;
            }
            row.append(py.None())?;
            out.append(row)?;
        }
        Ok(out)
    }

    #[staticmethod]
    fn streets<'py>(
        cells: &Obj<'py>,
        lat: f64,
        lon: f64,
        zoom: f64,
        radius: f64,
    ) -> PyResult<List<'py>> {
        streets(
            cells,
            View::new(lat, lon),
            zoom,
            radius.clamp(f64::NEG_INFINITY, core::STREET_RADIUS),
        )
    }
    #[staticmethod]
    fn hoods<'py>(
        cells: &Obj<'py>,
        lat: f64,
        lon: f64,
        radius: f64,
        skip: &Obj<'py>,
    ) -> PyResult<List<'py>> {
        points(cells, View::new(lat, lon), radius, Some(skip), 0)
    }
    #[staticmethod]
    fn pois<'py>(
        cells: &Obj<'py>,
        lat: f64,
        lon: f64,
        radius: f64,
        limit: isize,
    ) -> PyResult<List<'py>> {
        points(cells, View::new(lat, lon), radius, None, limit)
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("MAP_LABELS_ABI", 1)?;
    m.add_class::<MapLabels>()
}

struct Point<'py> {
    kind: &'static str,
    name: Obj<'py>,
    lat: f64,
    lon: f64,
    zoom: f64,
    rank: f64,
    extra: Obj<'py>,
    bearing: Option<f64>,
}
impl<'py> Point<'py> {
    fn row(self) -> PyResult<List<'py>> {
        let py = self.name.py();
        let row = PyList::empty(py);
        row.append(self.kind)?;
        row.append(self.name)?;
        row.append(py_round(self.lat, 6))?;
        row.append(py_round(self.lon, 6))?;
        row.append(self.zoom)?;
        row.append(99)?;
        if self.kind == "street" {
            row.append(self.rank as i32)?;
        } else {
            row.append(self.rank)?;
        }
        row.append(self.extra)?;
        row.append(self.bearing)?;
        Ok(row)
    }
}

// Keep numeric work apart from the Python callbacks. Only visible rows
// need text decoding, name cleanup, or regex checks.
fn visible(
    attrs: &Dict<'_>,
    asarray: &Obj<'_>,
    view: &View,
    radius: f64,
    pois: bool,
) -> PyResult<Vec<(usize, f64, f64, f64)>> {
    let py = attrs.py();
    let dtype = py.get_type::<PyFloat>();
    let conf = if pois {
        let Some(v) = attrs.get_item("confidence")? else {
            return Ok(Vec::new());
        };
        if v.is_none() {
            return Ok(Vec::new());
        }
        Some(
            asarray
                .call1((v, &dtype))?
                .extract::<PyReadonlyArray1<f64>>()?,
        )
    } else {
        None
    };
    let x = asarray
        .call1((attrs.as_any().get_item("cx")?, &dtype))?
        .extract::<PyReadonlyArray1<f64>>()?;
    let y = asarray
        .call1((attrs.as_any().get_item("cy")?, &dtype))?
        .extract::<PyReadonlyArray1<f64>>()?;
    let (x, y) = (x.as_array(), y.as_array());
    let conf = conf.as_ref().map(|v| v.as_array());
    if x.len() != y.len() || conf.as_ref().is_some_and(|a| a.len() != x.len()) {
        return Err(PyValueError::new_err("inconsistent map label columns"));
    }
    let scan = || {
        let mut out = Vec::new();
        for i in 0..x.len() {
            let score = conf.as_ref().map_or(1., |a| a[i]);
            if score >= core::CONFIDENCE && view.distance(y[i], x[i]) <= radius {
                out.push((i, y[i], x[i], score));
            }
        }
        out
    };
    Ok(if x.len() >= 1024 {
        py.detach(scan)
    } else {
        scan()
    })
}

fn points<'py>(
    cells: &Obj<'py>,
    view: View,
    radius: f64,
    skip: Option<&Obj<'py>>,
    limit: isize,
) -> PyResult<List<'py>> {
    let py = cells.py();
    let seen = PySet::empty(py)?;
    let asarray = py.import("numpy")?.getattr("asarray")?;
    let out = PyList::empty(py);
    let mut pois = Vec::new();
    for cell in cells.try_iter()? {
        let f = cell?;
        if f.is_none() {
            continue;
        }
        let ids = f.getattr(intern!(py, "ids"))?;
        if ids.len()? == 0 {
            continue;
        }
        let attrs = f.getattr(intern!(py, "attrs"))?;
        let attrs = attrs.cast::<PyDict>()?;
        let hits = visible(attrs, &asarray, &view, radius, skip.is_none())?;
        if hits.is_empty() {
            continue;
        }
        let names = get(attrs, "name")?;
        if let Some(skip) = skip {
            let sub = attrs.as_any().get_item("subtype")?;
            for (i, lat, lon, _) in hits {
                let name = clean(&names.get_item(i)?)?;
                let sub = sub.get_item(i)?.str()?;
                let Some((zoom, rank)) = core::district(sub.to_str()?) else {
                    continue;
                };
                let id = ids.get_item(i)?;
                if !name.is_truthy()? || seen.contains(&id)? || skip.call1((&name,))?.is_truthy()? {
                    continue;
                }
                seen.add(id)?;
                out.append(
                    Point {
                        kind: "district",
                        name,
                        lat,
                        lon,
                        zoom,
                        rank,
                        extra: sub.into_any(),
                        bearing: None,
                    }
                    .row()?,
                )?;
            }
            continue;
        }
        let status = get(attrs, "operating_status")?;
        let categories = get(attrs, "basic_category")?;
        let brands = get(attrs, "brand_name")?;
        for (i, lat, lon, conf) in hits {
            let id = ids.get_item(i)?;
            if seen.contains(&id)? {
                continue;
            }
            let name = text(&names, i)?;
            let status = text(&status, i)?;
            if !name.is_truthy()?
                || matches!(
                    status.to_str()?,
                    "closed" | "permanently_closed" | "temporarily_closed"
                )
            {
                continue;
            }
            let Some((group, base)) = poi_group(&text(&categories, i)?.into_any())? else {
                continue;
            };
            seen.add(id)?;
            let (zoom, rank) = core::poi_scores(group, base, conf, text(&brands, i)?.is_truthy()?);
            let name = clean(name.as_any())?;
            let key = name.extract::<String>()?;
            let point = Point {
                kind: "poi",
                name,
                lat,
                lon,
                zoom: py_round(zoom, 2),
                rank: py_round(rank, 2),
                extra: intern_group(py, group),
                bearing: None,
            };
            pois.push((key, point));
        }
    }
    // Stable sorting keeps the cell order for identically named ties.
    // Defer row allocation and coordinate rounding until after truncation.
    pois.sort_by(|(a, p), (b, q)| p.rank.total_cmp(&q.rank).then_with(|| a.cmp(b)));
    let keep = if limit < 0 {
        pois.len().saturating_sub(limit.unsigned_abs())
    } else {
        limit as usize
    };
    for (_, point) in pois.into_iter().take(keep) {
        out.append(point.row()?)?;
    }
    Ok(out)
}

fn intern_group<'py>(py: Python<'py>, key: &str) -> Obj<'py> {
    PyString::intern(py, key).into_any()
}

struct Segment<'py> {
    name: Bound<'py, PyString>,
    class: Bound<'py, PyString>,
    zoom: f64,
    rank: i32,
}

fn streets<'py>(cells: &Obj<'py>, view: View, zoom: f64, radius: f64) -> PyResult<List<'py>> {
    let py = cells.py();
    let seen = PySet::empty(py)?;
    let out = PyList::empty(py);
    let asarray = py.import("numpy")?.getattr("asarray")?;
    let mut done = HashMap::<String, Vec<(f64, f64)>>::new();
    let mut step = None;
    for cell in cells.try_iter()? {
        let f = cell?;
        if f.is_none() {
            continue;
        }
        let ids = f.getattr(intern!(py, "ids"))?;
        let n = ids.len()?;
        if n == 0 {
            continue;
        }
        let attrs = f.getattr(intern!(py, "attrs"))?;
        let attrs = attrs.cast::<PyDict>()?;
        let names = get(attrs, "name")?;
        let classes = get(attrs, "class")?;
        if names.is_none() || classes.is_none() {
            continue;
        }
        let mut roads = Vec::new();
        for i in 0..n {
            let name = names.get_item(i)?.str()?;
            let class = classes.get_item(i)?.str()?;
            if !name.is_truthy()? {
                continue;
            }
            let Some((zoom, rank)) = core::street(class.to_str()?) else {
                continue;
            };
            let id = ids.get_item(i)?;
            if seen.contains(&id)? {
                continue;
            }
            seen.add(id)?;
            roads.push((
                i,
                Segment {
                    name,
                    class,
                    zoom,
                    rank,
                },
            ));
        }
        if roads.is_empty() {
            continue;
        }
        let offsets = |key: &str| -> PyResult<PyReadonlyArray1<i64>> {
            Ok(asarray
                .call1((f.getattr(key)?, "int64"))?
                .extract::<PyReadonlyArray1<i64>>()?)
        };
        let parts = offsets("part_off")?;
        let rings = offsets("ring_off")?;
        let coords = offsets("coord_off")?;
        let (p, r, c) = (parts.as_array(), rings.as_array(), coords.as_array());
        let mut starts = Vec::new();
        let mut ends = Vec::new();
        let mut meta = Vec::new();
        let invalid = || PyValueError::new_err("invalid road geometry offsets");
        for (i, road) in &roads {
            if *i + 1 >= p.len() || p[*i] < 0 || p[*i + 1] as usize >= r.len() {
                return Err(invalid());
            }
            for part in p[*i] as usize..p[*i + 1] as usize {
                if r[part] < 0 || r[part + 1] as usize >= c.len() {
                    return Err(invalid());
                }
                for ring in r[part] as usize..r[part + 1] as usize {
                    let (a, b) = (c[ring], c[ring + 1]);
                    if a < 0 {
                        return Err(invalid());
                    }
                    if b.saturating_sub(a) >= 2 {
                        starts.push(a);
                        ends.push(b);
                        meta.push(road);
                    }
                }
            }
        }
        if starts.is_empty() {
            continue;
        }
        let gap = match step {
            Some(v) => v,
            None => {
                let v = spacing(py, zoom)?;
                step = Some(v);
                v
            }
        };
        let xy = asarray
            .call1((f.getattr(intern!(py, "lonlat"))?, py.get_type::<PyFloat>()))?
            .extract::<PyReadonlyArray2<f64>>()?;
        let xy = xy.as_array();
        if xy.ncols() < 2 || ends.iter().any(|&v| v as usize > xy.nrows()) {
            return Err(invalid());
        }
        // Avoid concatenating all cells and copying a second time through
        // NumPy. Keep the original per-polyline traversal order.
        let (fi, lon, lat, br) = py.detach(|| {
            let pts = xy.outer_iter().map(|p| [p[0], p[1]]).collect::<Vec<_>>();
            streetlabels::label_points(&pts, &starts, &ends, gap)
        });
        let mut labels = HashMap::new();
        for (j, &feature) in fi.iter().enumerate() {
            let (lat, lon) = (lat[j], lon[j]);
            let d = view.distance(lat, lon);
            if d > radius || d.is_nan() || radius.is_nan() {
                continue;
            }
            let road = meta[feature as usize];
            let name = match labels.entry(feature) {
                std::collections::hash_map::Entry::Occupied(e) => e.into_mut(),
                std::collections::hash_map::Entry::Vacant(e) => {
                    e.insert(street_text(road.name.as_any())?)
                }
            };
            let s = name.extract::<&str>()?;
            if s.is_empty() {
                continue;
            }
            let pos = (lat, lon);
            let near = done.entry(s.to_owned()).or_default();
            if near.iter().any(|&q| view.near_label(q, pos, gap * 0.6)) {
                continue;
            }
            near.push(pos);
            out.append(
                Point {
                    kind: "street",
                    name: name.clone(),
                    lat,
                    lon,
                    zoom: road.zoom,
                    rank: road.rank as f64,
                    extra: road.class.clone().into_any(),
                    bearing: Some(py_round(br[j], 1)),
                }
                .row()?,
            )?;
        }
    }
    Ok(out)
}
