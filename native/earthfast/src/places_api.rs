//! The mod's api.places and api.buildings. Consume the unkept-layer
//! iterator one cell at a time. No table of wide-query layers is built.
mod core;
use crate::roadnet::pyfloat::py_round;
use core::{Categories, Center, Hit, Query};
use numpy::{PyReadonlyArray1, PyReadonlyArray2};
use pyo3::{
    exceptions::{PyTypeError, PyValueError},
    intern,
    prelude::*,
    types::{PyBool, PyDict, PyFloat, PyList, PySet, PySlice, PyString},
};
type Obj<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

fn get<'py>(d: &Dict<'py>, k: &str) -> PyResult<Obj<'py>> {
    Ok(d.get_item(k)?
        .unwrap_or_else(|| d.py().None().into_bound(d.py())))
}

fn num(d: &Dict<'_>, key: &str, default: Option<f64>) -> PyResult<Option<f64>> {
    let v = get(d, key)?;
    if v.is_none() {
        return Ok(default);
    }
    let py = v.py();
    match py.get_type::<PyFloat>().call1((v,)) {
        Ok(x) => {
            let f = x.extract::<f64>()?;
            Ok(f.is_finite().then_some(f))
        }
        Err(e) if e.is_instance_of::<PyTypeError>(py) || e.is_instance_of::<PyValueError>(py) => {
            Ok(None)
        }
        Err(e) => Err(e),
    }
}

fn cursor_key<'py>(c: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    let py = c.py();
    let parts = c.str()?.call_method1(intern!(py, "partition"), ("|",))?;
    let pid = parts.get_item(2)?;
    if !pid.is_truthy()? {
        return Ok(None);
    }
    let distance = match py.get_type::<PyFloat>().call1((parts.get_item(0)?,)) {
        Ok(v) => v.extract::<f64>()?,
        Err(e) if e.is_instance_of::<PyValueError>(py) => return Ok(None),
        Err(e) => return Err(e),
    };
    if !distance.is_finite() {
        return Ok(None);
    }
    Ok(Some((distance, pid).into_pyobject(py)?.into_any()))
}

fn reach(lat: f64, lon: f64, radius: f64, cells: &Obj<'_>, side: f64) -> PyResult<(f64, bool)> {
    match cells.call1((lat, lon, radius)) {
        Ok(v) if v.len()? <= core::CACHED_CELLS_MAX => return Ok((radius, false)),
        Ok(_) => (),
        // cells_for_bbox refuses a box larger than its own 4096-cell cap.
        Err(e) if e.is_instance_of::<PyValueError>(cells.py()) => (),
        Err(e) => return Err(e),
    }
    Ok((radius.min(core::capped_radius(lat, side)), true))
}

#[pyclass(frozen, module = "earthfast")]
struct PlaceMatcher {
    categories: Categories,
    poi_group: Py<PyAny>,
}
#[pymethods]
impl PlaceMatcher {
    fn __call__(&self, py: Python<'_>, cat: &str, tax: &str) -> PyResult<bool> {
        if self.categories.direct(cat, tax) {
            return Ok(true);
        }
        if !self.categories.needs_group() {
            return Ok(false);
        }
        let group = self.poi_group.bind(py).call1((cat,))?;
        Ok(!group.is_none() && self.categories.group(group.extract::<&str>()?))
    }
}

#[pyclass(frozen, module = "earthfast")]
struct PlacesApi;

type Response<'py> = (Option<Dict<'py>>, Option<String>);

#[pymethods]
impl PlacesApi {
    #[classattr]
    const RADIUS_DEFAULT_M: f64 = core::RADIUS_DEFAULT_M;
    #[classattr]
    const RADIUS_MAX_M: f64 = core::RADIUS_MAX_M;
    #[classattr]
    const RADIUS_WIDE_MAX_M: f64 = core::RADIUS_WIDE_MAX_M;
    #[classattr]
    const CACHED_CELLS_MAX: usize = core::CACHED_CELLS_MAX;
    #[classattr]
    const LIMIT_DEFAULT: usize = core::LIMIT_DEFAULT;
    #[classattr]
    const LIMIT_MAX: usize = core::LIMIT_MAX;
    #[classattr]
    const CATEGORIES_MAX: usize = core::CATEGORIES_MAX;
    #[classattr]
    const BUILDINGS_RADIUS_MAX_M: f64 = core::BUILDINGS_RADIUS_MAX_M;
    #[classattr]
    const BUILDINGS_MAX: usize = core::BUILDINGS_MAX;
    #[classattr]
    const OUTLINE_MAX_POINTS: usize = core::OUTLINE_MAX_POINTS;
    #[classattr]
    const CURSOR_MAX_LEN: usize = core::CURSOR_MAX_LEN;

    #[staticmethod]
    fn cached_reach<'py>(
        lat: f64,
        lon: f64,
        radius: &Obj<'py>,
        cells: &Obj<'py>,
        side: f64,
    ) -> PyResult<(Obj<'py>, bool)> {
        let r = radius.extract::<f64>()?;
        let (value, cut) = reach(lat, lon, r, cells, side)?;
        let out = if value == r {
            radius.clone()
        } else {
            value.into_pyobject(radius.py())?.into_any()
        };
        Ok((out, cut))
    }

    #[staticmethod]
    fn request<'py>(d: &Dict<'py>, cells: &Obj<'py>, side: f64) -> PyResult<Response<'py>> {
        let py = d.py();
        let fail = |s: &str| Ok((None, Some(s.to_owned())));
        let (Some(lat), Some(lon)) = (num(d, "lat", None)?, num(d, "lon", None)?) else {
            return fail("bad coordinates");
        };
        if lat.abs() > 90. || lon.abs() > 180. {
            return fail("bad coordinates");
        }
        let (Some(radius), Some(limit), Some(conf)) = (
            num(d, "radius", Some(core::RADIUS_DEFAULT_M))?,
            num(d, "limit", Some(core::LIMIT_DEFAULT as f64))?,
            num(d, "minConfidence", Some(0.))?,
        ) else {
            return fail("radius, limit and minConfidence must be numbers");
        };
        let cat = get(d, "categories")?;
        let cats = PyList::empty(py);
        if !(cat.is_none() || (cat.is_instance_of::<PyDict>() && cat.len()? == 0)) {
            let why = || {
                format!(
                    "categories must be a list of at most {} strings",
                    core::CATEGORIES_MAX
                )
            };
            let Ok(items) = cat.cast::<PyList>() else {
                return fail(&why());
            };
            if items.len() > core::CATEGORIES_MAX {
                return fail(&why());
            }
            for item in items.iter() {
                if !item.is_instance_of::<PyString>() {
                    return fail(&why());
                }
                let v = item.call_method0(intern!(py, "strip"))?;
                if v.is_truthy()? {
                    cats.append(v.call_method0(intern!(py, "lower"))?)?;
                }
            }
        }
        let cursor = get(d, "cursor")?;
        if !cursor.is_none()
            && (!cursor.is_instance_of::<PyString>()
                || cursor.len()? > core::CURSOR_MAX_LEN
                || cursor_key(&cursor)?.is_none())
        {
            return fail("bad cursor");
        }
        let cached = get(d, "cachedOnly")?.is(&PyBool::new(py, true));
        let q = match Query::new(lat, lon, radius, conf, limit, cached, !cats.is_empty()) {
            Ok(q) => q,
            Err(msg) => return fail(&msg),
        };
        let (radius, truncated) = if cached {
            reach(q.lat, q.lon, q.radius, cells, side)?
        } else {
            (q.radius, false)
        };
        let out = PyDict::new(py);
        out.set_item("lat", q.lat)?;
        out.set_item("lon", q.lon)?;
        out.set_item("radius", radius)?;
        out.set_item("truncated", truncated)?;
        out.set_item("limit", q.limit)?;
        out.set_item("categories", cats)?;
        out.set_item("cached_only", cached)?;
        out.set_item("cursor", cursor)?;
        out.set_item("buildings", get(d, "buildings")?.is(&PyBool::new(py, true)))?;
        out.set_item("min_conf", q.min_conf)?;
        Ok((Some(out), None))
    }

    #[staticmethod]
    fn matcher(categories: &Obj<'_>, poi_group: Py<PyAny>) -> PyResult<PlaceMatcher> {
        let items = if categories.is_truthy()? {
            categories
                .try_iter()?
                .map(|v| v?.extract::<String>())
                .collect::<PyResult<Vec<_>>>()?
        } else {
            Vec::new()
        };
        Ok(PlaceMatcher {
            categories: Categories::new(items),
            poi_group,
        })
    }

    #[staticmethod]
    fn page<'py>(
        keyed: &Obj<'py>,
        cursor: &Obj<'py>,
        limit: isize,
    ) -> PyResult<(List<'py>, Option<String>)> {
        let py = keyed.py();
        let size = keyed.len()? as isize;
        let mut start = 0;
        if !cursor.is_none() {
            let key = cursor_key(cursor)?.unwrap_or_else(|| py.None().into_bound(py));
            // Keyed rows are ordered by (rounded distance, id), even if a
            // subsequent fetch inserted closer rows before this cursor.
            let mut hi = size;
            while start < hi {
                let mid = start + (hi - start) / 2;
                if keyed.get_item(mid)?.get_item(0)?.gt(&key)? {
                    hi = mid;
                } else {
                    start = mid + 1;
                }
            }
        }
        let end = start.saturating_add(limit);
        let chunk = keyed.get_item(PySlice::new(py, start, end, 1))?;
        let next = if end < size && chunk.len()? > 0 {
            let k = chunk.get_item(-1)?.get_item(0)?;
            Some(format!(
                "{:.2}|{}",
                k.get_item(0)?.extract::<f64>()?,
                k.get_item(1)?.str()?
            ))
        } else {
            None
        };
        let out = PyList::empty(py);
        for row in chunk.try_iter()? {
            out.append(row?.get_item(1)?)?;
        }
        Ok((out, next))
    }

    #[staticmethod]
    fn place_rows<'py>(
        cells: &Obj<'py>,
        lat: f64,
        lon: f64,
        radius: f64,
        matcher: &Obj<'py>,
        minimum: f64,
        clean: &Obj<'py>,
    ) -> PyResult<List<'py>> {
        place_rows(
            cells,
            Center::new(lat, lon),
            radius,
            matcher,
            minimum,
            clean,
        )
    }

    #[staticmethod]
    fn building_rows<'py>(
        cells: &Obj<'py>,
        lat: f64,
        lon: f64,
        radius: f64,
        limit: isize,
        clean: &Obj<'py>,
    ) -> PyResult<List<'py>> {
        building_rows(
            cells,
            Center::new(lat, lon),
            radius.min(core::BUILDINGS_RADIUS_MAX_M),
            limit,
            clean,
        )
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("PLACES_API_ABI", 1)?;
    m.add_class::<PlacesApi>()
}

// The confidence column is optional. No NaN or empty-string arrays
// need to be materialized for missing fields.
fn hits(
    attrs: &Dict<'_>,
    count: usize,
    center: &Center,
    radius: f64,
    minimum: Option<f64>,
    asarray: &Obj<'_>,
) -> PyResult<Vec<Hit>> {
    let py = attrs.py();
    let dtype = py.get_type::<PyFloat>();
    let cx = asarray.call1((attrs.as_any().get_item(intern!(py, "cx"))?, &dtype))?;
    let cy = asarray.call1((attrs.as_any().get_item(intern!(py, "cy"))?, &dtype))?;
    let conf = if minimum.is_some() {
        match attrs.get_item(intern!(py, "confidence"))? {
            Some(v) if !v.is_none() => Some(asarray.call1((v, &dtype))?),
            _ => None,
        }
    } else {
        None
    };
    let cx = cx.extract::<PyReadonlyArray1<f64>>()?;
    let cy = cy.extract::<PyReadonlyArray1<f64>>()?;
    let conf = conf
        .as_ref()
        .map(|a| a.extract::<PyReadonlyArray1<f64>>())
        .transpose()?;
    let (x, y) = (cx.as_array(), cy.as_array());
    let conf = conf.as_ref().map(|a| a.as_array());
    if x.len() != count || y.len() != count || conf.as_ref().is_some_and(|a| a.len() != count) {
        return Err(PyValueError::new_err("inconsistent map layer lengths"));
    }
    let scan = || {
        core::scan(center, radius, minimum, count, |i| {
            (y[i], x[i], conf.as_ref().map_or(f64::NAN, |a| a[i]))
        })
    };
    // Finish reading borrowed buffers before calling the label or match callbacks.
    Ok(if count >= 1024 {
        py.detach(scan)
    } else {
        scan()
    })
}

fn text<'py>(column: &Obj<'py>, index: usize) -> PyResult<Obj<'py>> {
    Ok(if column.is_none() {
        PyString::new(column.py(), "").into_any()
    } else {
        column.get_item(index)?
    })
}

fn place_rows<'py>(
    cells: &Obj<'py>,
    center: Center,
    radius: f64,
    matcher: &Obj<'py>,
    minimum: f64,
    clean: &Obj<'py>,
) -> PyResult<List<'py>> {
    let py = cells.py();
    let out = PyList::empty(py);
    let seen = PySet::empty(py)?;
    let asarray = py.import("numpy")?.getattr("asarray")?;
    let native = matcher.cast::<PlaceMatcher>().ok().map(|m| m.get());
    let filtered = matcher.is_truthy()?;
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
        let cats = get(attrs, "basic_category")?;
        let taxes = get(attrs, "taxonomy")?;
        let status = get(attrs, "operating_status")?;
        for h in hits(attrs, n, &center, radius, Some(minimum), &asarray)? {
            let i = h.index;
            let id = ids.get_item(i)?.str()?;
            let name = clean.call1((text(&names, i)?,))?;
            if !name.is_truthy()? || seen.contains(&id)? {
                continue;
            }
            let cat = text(&cats, i)?.str()?.call_method0(intern!(py, "lower"))?;
            let tax = text(&taxes, i)?.str()?.call_method0(intern!(py, "lower"))?;
            let matched = if let Some(m) = native {
                m.__call__(py, cat.extract::<&str>()?, tax.extract::<&str>()?)?
            } else {
                !filtered || matcher.call1((&cat, &tax))?.is_truthy()?
            };
            if !matched {
                continue;
            }
            seen.add(&id)?;
            let row = PyDict::new(py);
            row.set_item(intern!(py, "id"), &id)?;
            row.set_item(intern!(py, "name"), name)?;
            row.set_item(
                intern!(py, "category"),
                if cat.is_truthy()? { cat } else { tax },
            )?;
            row.set_item(intern!(py, "lat"), py_round(h.lat, 6))?;
            row.set_item(intern!(py, "lon"), py_round(h.lon, 6))?;
            row.set_item(
                intern!(py, "confidence"),
                h.conf.is_finite().then(|| py_round(h.conf, 3)),
            )?;
            row.set_item(intern!(py, "open"), text(&status, i)?.str()?)?;
            out.append(((py_round(h.distance, 2), id), row))?;
        }
    }
    // Each accepted id is unique, so tuple comparison stops at the key.
    out.sort()?;
    Ok(out)
}

struct Building<'py> {
    distance: f64,
    id: String,
    cell: Obj<'py>,
    index: usize,
    ring: usize,
    lat: f64,
    lon: f64,
}
impl Ord for Building<'_> {
    fn cmp(&self, other: &Self) -> std::cmp::Ordering {
        self.distance
            .total_cmp(&other.distance)
            .then_with(|| self.id.cmp(&other.id))
    }
}
impl PartialOrd for Building<'_> {
    fn partial_cmp(&self, other: &Self) -> Option<std::cmp::Ordering> {
        Some(self.cmp(other))
    }
}
impl PartialEq for Building<'_> {
    fn eq(&self, other: &Self) -> bool {
        self.cmp(other).is_eq()
    }
}
impl Eq for Building<'_> {}

fn building_rows<'py>(
    cells: &Obj<'py>,
    center: Center,
    radius: f64,
    limit: isize,
    clean: &Obj<'py>,
) -> PyResult<List<'py>> {
    let py = cells.py();
    let asarray = py.import("numpy")?.getattr("asarray")?;
    let mut seen = std::collections::HashSet::new();
    // Keep at most 'limit' candidates and only expand their outlines.
    let mut best = std::collections::BinaryHeap::new();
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
        let hits = hits(attrs.cast::<PyDict>()?, n, &center, radius, None, &asarray)?;
        if hits.is_empty() {
            continue;
        }
        let parts = f.getattr(intern!(py, "part_off"))?;
        let rings = f.getattr(intern!(py, "ring_off"))?;
        for h in hits {
            let i = h.index;
            let id = ids.get_item(i)?.str()?.extract::<String>()?;
            let p = parts.get_item(i)?.extract::<usize>()?;
            if seen.contains(&id) || parts.get_item(i + 1)?.extract::<usize>()? <= p {
                continue;
            }
            let ring = rings.get_item(p)?.extract::<usize>()?;
            if rings.get_item(p + 1)?.extract::<usize>()? <= ring {
                continue;
            }
            seen.insert(id.clone());
            let candidate = Building {
                distance: py_round(h.distance, 2),
                id,
                cell: f.clone(),
                index: i,
                ring,
                lat: h.lat,
                lon: h.lon,
            };
            if limit >= 0 && best.len() >= limit as usize {
                if let Some(mut worst) = best.peek_mut() {
                    if candidate < *worst {
                        *worst = candidate;
                    }
                }
            } else {
                best.push(candidate);
            }
        }
    }
    let out = PyList::empty(py);
    let mut sorted = best.into_sorted_vec();
    if limit < 0 {
        sorted.truncate(sorted.len().saturating_sub(limit.unsigned_abs()));
    }
    for b in sorted {
        let f = &b.cell;
        let attrs = f.getattr(intern!(py, "attrs"))?;
        let attrs = attrs.cast::<PyDict>()?;
        let offsets = f.getattr(intern!(py, "coord_off"))?;
        let start = offsets.get_item(b.ring)?.extract::<isize>()?;
        let end = offsets.get_item(b.ring + 1)?.extract::<isize>()?;
        let ring = f
            .getattr(intern!(py, "lonlat"))?
            .get_item(PySlice::new(py, start, end, 1))?;
        let arr = asarray.call1((ring, py.get_type::<PyFloat>()))?;
        let points = arr.extract::<PyReadonlyArray2<f64>>()?;
        let points = points.as_array();
        if points.ncols() < 2 {
            return Err(PyValueError::new_err("invalid building coordinates"));
        }
        let outline = PyList::empty(py);
        for i in core::outline(points.nrows()) {
            let pair = PyList::new(
                py,
                [py_round(points[[i, 1]], 6), py_round(points[[i, 0]], 6)],
            )?;
            outline.append(pair)?;
        }
        let row = PyDict::new(py);
        row.set_item(intern!(py, "id"), b.id)?;
        row.set_item(intern!(py, "lat"), py_round(b.lat, 6))?;
        row.set_item(intern!(py, "lon"), py_round(b.lon, 6))?;
        for (key, source) in [("height", "height"), ("levels", "num_floors")] {
            let col = get(attrs, source)?;
            let n = if col.is_none() {
                f64::NAN
            } else {
                col.get_item(b.index)?.extract::<f64>()?
            };
            row.set_item(key, n.is_finite().then(|| py_round(n, 1)))?;
        }
        row.set_item(
            intern!(py, "name"),
            clean.call1((text(&get(attrs, "name")?, b.index)?,))?,
        )?;
        row.set_item(
            intern!(py, "class"),
            text(&get(attrs, "class")?, b.index)?.str()?,
        )?;
        row.set_item(intern!(py, "outline"), outline)?;
        out.append(row)?;
    }
    Ok(out)
}
