//! Search spelling, ranking and road proximity for geocode.py. Fold each
//! result once per merge. Unicode normalization and character properties
//! use the runtime's tables to keep existing queries byte compatible.
mod core;
use crate::roadnet::pyfloat::py_round;
use core::{Factors, Location, RoadView, Text};
use numpy::{PyReadonlyArray1, PyReadonlyArray2};
use pyo3::{
    exceptions::PyValueError,
    intern,
    prelude::*,
    types::{PyDict, PyFloat, PyList, PyString},
};
type Obj<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

fn get<'py>(r: &Dict<'py>, key: &str) -> PyResult<Obj<'py>> {
    Ok(r.get_item(key)?
        .unwrap_or_else(|| r.py().None().into_bound(r.py())))
}
fn or_empty<'py>(s: &Obj<'py>) -> PyResult<Obj<'py>> {
    if s.is_truthy()? {
        Ok(s.clone())
    } else {
        Ok(PyString::new(s.py(), "").into_any())
    }
}
fn location(r: &Dict<'_>) -> PyResult<Location> {
    Ok(Location(
        r.as_any().get_item("lat")?.extract()?,
        r.as_any().get_item("lon")?.extract()?,
    ))
}
fn center(lat: Option<f64>, lon: Option<f64>) -> Option<Location> {
    lat.zip(lon).map(|(y, x)| Location(y, x))
}

fn has_digit(py: Python<'_>, input: &str) -> PyResult<bool> {
    if input.is_ascii() {
        return Ok(input.bytes().any(|b| b.is_ascii_digit()));
    }
    for c in input.chars() {
        if c.is_ascii_digit()
            || (!c.is_ascii()
                && c.into_pyobject(py)?
                    .call_method0(intern!(py, "isdigit"))?
                    .is_truthy()?)
        {
            return Ok(true);
        }
    }
    Ok(false)
}

#[pyclass(frozen, module = "earthfast")]
struct GeocodeRanking {
    normalize: Py<PyAny>,
    combining: Py<PyAny>,
}

struct Ranked<'py> {
    data: Dict<'py>,
    name: Text,
    kind: String,
    fit: f64,
    score: f64,
}

impl GeocodeRanking {
    fn spelling(&self, py: Python<'_>, s: &str) -> PyResult<String> {
        if s.is_ascii() {
            return Ok(core::fold(s.to_ascii_lowercase()));
        }
        let folded = PyString::new(py, s).call_method0(intern!(py, "casefold"))?;
        let normalized = self.normalize.bind(py).call1(("NFKD", folded))?;
        let mut value = String::with_capacity(s.len());
        for c in normalized.extract::<&str>()?.chars() {
            if c.is_ascii() {
                value.push(c);
                continue;
            }
            let item = c.into_pyobject(py)?;
            if !self.combining.bind(py).call1((&item,))?.is_truthy()? {
                value.push(if item.call_method0(intern!(py, "isalnum"))?.is_truthy()? {
                    c
                } else {
                    ' '
                });
            }
        }
        Ok(core::fold(value))
    }

    fn text(&self, s: &Obj<'_>) -> PyResult<Text> {
        if !s.is_truthy()? {
            return Ok(Text::new(String::new(), false));
        }
        let value = s.str()?;
        let value = value.to_str()?;
        Ok(Text::new(
            self.spelling(s.py(), value)?,
            has_digit(s.py(), value)?,
        ))
    }
    fn fit(&self, q: &Text, name: &Text, data: &Dict<'_>) -> PyResult<f64> {
        let detail = or_empty(&get(data, "detail")?)?;
        let area = or_empty(&get(data, "where")?)?;
        let detail = match (detail.extract::<&str>()?, area.extract::<&str>()?) {
            ("", "") => String::new(),
            ("", part) | (part, "") => self.spelling(data.py(), part)?,
            (d, a) => self.spelling(data.py(), &format!("{d} {a}"))?,
        };
        Ok(core::fit(q, name, &detail))
    }
    fn ranked<'py>(
        &self,
        q: &Text,
        data: Dict<'py>,
        center: Option<Location>,
    ) -> PyResult<Ranked<'py>> {
        let py = data.py();
        let name = self.text(&data.as_any().get_item(intern!(py, "name"))?)?;
        let kind = or_empty(&get(&data, "kind")?)?.extract::<String>()?;
        let fit = self.fit(q, &name, &data)?;
        let rank = match data.get_item(intern!(py, "rank"))? {
            Some(n) => n.extract::<f64>()?,
            None => 9.,
        };
        let importance = get(&data, "importance")?;
        let importance = if importance.is_truthy()? {
            py.get_type::<PyFloat>()
                .call1((importance,))?
                .extract::<f64>()?
        } else {
            0.
        };
        let distance = if let Some(c) = center {
            Some(c.km(location(&data)?))
        } else {
            None
        };
        let number =
            q.digits && has_digit(py, or_empty(&get(&data, "detail")?)?.extract::<&str>()?)?;
        let score = core::score(
            q,
            &name,
            fit,
            Factors {
                wiki: core::wiki(&kind),
                rank,
                importance,
                distance,
                number,
            },
        );
        Ok(Ranked {
            data,
            name,
            kind,
            fit,
            score,
        })
    }
}

#[pymethods]
impl GeocodeRanking {
    #[new]
    fn new(normalize: Py<PyAny>, combining: Py<PyAny>) -> Self {
        Self {
            normalize,
            combining,
        }
    }
    #[classattr]
    const WEAK: f64 = core::WEAK;
    #[classattr]
    const KEEP: f64 = core::KEEP;
    #[classattr]
    const FLOOR: f64 = core::FLOOR;

    fn fold(&self, text: &Obj<'_>) -> PyResult<String> {
        let raw = or_empty(text)?.str()?;
        self.spelling(text.py(), raw.to_str()?)
    }
    fn match_score(&self, q: &Obj<'_>, name: &Obj<'_>, detail: &Obj<'_>) -> PyResult<f64> {
        Ok(core::fit(
            &self.text(q)?,
            &self.text(name)?,
            &self.fold(detail)?,
        ))
    }
    fn fits(&self, q: &Obj<'_>, r: &Dict<'_>) -> PyResult<f64> {
        self.fit(
            &self.text(q)?,
            &self.text(&r.as_any().get_item("name")?)?,
            r,
        )
    }
    fn street_like(&self, q: &Obj<'_>) -> PyResult<bool> {
        Ok(self.text(q)?.street())
    }
    #[staticmethod]
    fn km(lat1: f64, lon1: f64, lat2: f64, lon2: f64) -> f64 {
        Location(lat1, lon1).km(Location(lat2, lon2))
    }
    #[staticmethod]
    fn category_km(lat1: f64, lon1: f64, lat2: f64, lon2: f64) -> f64 {
        Location(lat1, lon1).globe(Location(lat2, lon2))
    }
    #[staticmethod]
    fn same(a: String, b: String, d: f64, encyclopedia: bool) -> bool {
        core::same(&Text::new(a, false), &Text::new(b, false), d, encyclopedia)
    }
    fn score(
        &self,
        q: &Obj<'_>,
        r: &Dict<'_>,
        lat: Option<f64>,
        lon: Option<f64>,
    ) -> PyResult<f64> {
        Ok(self
            .ranked(&self.text(q)?, r.clone(), center(lat, lon))?
            .score)
    }

    fn merge<'py>(
        &self,
        q: &Obj<'py>,
        results: &Obj<'py>,
        lat: Option<f64>,
        lon: Option<f64>,
        limit: isize,
    ) -> PyResult<List<'py>> {
        let py = q.py();
        let q = self.text(q)?;
        let center = center(lat, lon);
        let mut ranked = Vec::new();
        for row in results.try_iter()? {
            ranked.push(self.ranked(&q, row?.cast_into::<PyDict>()?, center)?);
        }
        ranked.sort_by(|a, b| b.score.total_cmp(&a.score));
        let mut unique: Vec<Ranked<'py>> = Vec::new();
        'next: for r in ranked {
            for previous in &mut unique {
                let d = location(&previous.data)?.km(location(&r.data)?);
                if !core::same(
                    &previous.name,
                    &r.name,
                    d,
                    core::wiki(&previous.kind) && core::wiki(&r.kind),
                ) {
                    continue;
                }
                if !get(&previous.data, "detail")?.is_truthy()? {
                    let detail = get(&r.data, "detail")?;
                    if detail.is_truthy()? {
                        // Never change a source row in the provider cache.
                        previous.data = previous.data.copy()?;
                        previous.data.set_item("detail", detail)?;
                        previous.fit = self.fit(&q, &previous.name, &previous.data)?;
                    }
                }
                continue 'next;
            }
            unique.push(r);
        }
        let cutoff = if unique.first().is_some_and(|row| row.fit >= core::WEAK) {
            core::KEEP
        } else {
            core::FLOOR
        };
        unique.retain(|v| v.fit >= cutoff);
        let n = length(unique.len(), limit);
        let out = PyList::empty(py);
        for r in unique.into_iter().take(n) {
            let row = PyDict::new(py);
            row.set_item("name", r.data.as_any().get_item("name")?)?;
            row.set_item("detail", or_empty(&get(&r.data, "detail")?)?)?;
            row.set_item("kind", or_empty(&get(&r.data, "kind")?)?)?;
            row.set_item("lat", r.data.as_any().get_item("lat")?)?;
            row.set_item("lon", r.data.as_any().get_item("lon")?)?;
            row.set_item("score", py_round(r.score, 3))?;
            row.set_item("country", or_empty(&get(&r.data, "country")?)?)?;
            row.set_item("result_type", core::result_type(&r.kind))?;
            if let Some(c) = center {
                row.set_item("distance_mi", c.globe(location(&r.data)?) / 1.609344)?;
            }
            if out.is_empty() && r.name.compact == q.compact && !q.street() && !q.digits {
                row.set_item("sure", true)?;
            }
            out.append(row)?;
        }
        Ok(out)
    }

    fn merge_categories<'py>(
        &self,
        q: &Obj<'py>,
        normal: &Obj<'py>,
        categories: &Obj<'py>,
        hit: &Obj<'py>,
        limit: usize,
    ) -> PyResult<List<'py>> {
        let py = q.py();
        let q = self.text(q)?;
        let mode = if hit.is_none() {
            None
        } else {
            Some(hit.get_item(1)?)
        };
        let ambiguous =
            mode.as_ref().is_some_and(|v| v.is_none()) && q.folded.split_whitespace().count() == 1;
        let mut exact = None;
        let mut strong = Vec::new();
        for item in normal.try_iter()? {
            let row = item?.cast_into::<PyDict>()?;
            let name = self.text(&row.as_any().get_item("name")?)?;
            if name.folded == q.folded {
                exact.get_or_insert(row);
            } else if self.fit(&q, &name, &row)? >= core::WEAK {
                strong.push((!name.folded.starts_with(&q.folded), row));
            }
        }
        if ambiguous {
            strong.sort_by_key(|(other, _)| *other);
        }
        let mut ordered = Vec::new();
        if ambiguous || mode.is_some_and(|v| !v.is_none()) {
            ordered.extend(exact.take());
        }
        ordered.extend(strong.into_iter().map(|(_, v)| v).take(2 - ordered.len()));
        let mut local = Vec::new();
        let mut famous = Vec::new();
        for item in categories.try_iter()? {
            let row = item?.cast_into::<PyDict>()?;
            let source = get(&row, "source")?;
            let (list, rank) = if source.eq("overpass")? && !get(&row, "unnamed")?.is_truthy()? {
                (&mut local, 0.)
            } else if source.eq("wikidata")? {
                (
                    &mut famous,
                    -row.get_item("links")?
                        .map(|v| v.extract::<f64>())
                        .transpose()?
                        .unwrap_or(0.),
                )
            } else {
                continue;
            };
            list.push((
                rank,
                row.as_any().get_item("distance")?.extract::<f64>()?,
                row.as_any().get_item("name")?.extract::<String>()?,
                row,
            ));
        }
        for list in [&mut local, &mut famous] {
            list.sort_by(|a, b| {
                a.0.total_cmp(&b.0)
                    .then_with(|| a.1.total_cmp(&b.1))
                    .then_with(|| a.2.cmp(&b.2))
            });
        }
        // Reserve two slots for notable destinations. Revisit the local
        // list after deduplication to fill any remaining space.
        let quota = limit
            .saturating_sub(ordered.len() + usize::from(exact.is_some()) + famous.len().min(2));
        ordered.extend(local.iter().take(quota).map(|v| v.3.clone()));
        ordered.extend(exact);
        ordered.extend(famous.into_iter().chain(local).map(|v| v.3));
        let out = PyList::empty(py);
        let mut selected = Vec::<(Location, Text)>::new();
        for r in ordered {
            let xy = location(&r)?;
            let name = self.text(&r.as_any().get_item("name")?)?;
            if selected
                .iter()
                .any(|(pt, other)| core::same(other, &name, pt.globe(xy), false))
            {
                continue;
            }
            selected.push((xy, name));
            let item = PyDict::new(py);
            for key in ["name", "detail", "kind", "lat", "lon"] {
                item.set_item(key, r.as_any().get_item(key)?)?;
            }
            if get(&r, "category")?.is_truthy()? {
                item.set_item("result_type", "category")?;
            } else if let Some(v) = r.get_item("result_type")? {
                item.set_item("result_type", v)?;
            } else {
                item.set_item("result_type", "name")?;
            }
            for key in ["distance_mi", "country"] {
                if let Some(v) = r.get_item(key)? {
                    item.set_item(key, v)?;
                }
            }
            out.append(item)?;
            if out.len() == limit {
                break;
            }
        }
        Ok(out)
    }

    #[staticmethod]
    fn variants<'py>(q: &Obj<'py>) -> PyResult<List<'py>> {
        let py = q.py();
        let words = q.call_method0(intern!(py, "split"))?;
        let words = words.cast::<PyList>()?;
        let out = PyList::empty(py);
        if words.len() < 2 {
            return Ok(out);
        }
        if words.len() == 2 {
            out.append(
                words
                    .get_item(0)?
                    .add(words.get_item(1)?.call_method0(intern!(py, "lower"))?)?,
            )?;
        }
        let mut ranked = Vec::new();
        for word in words.iter() {
            let n = word.len()?;
            if n >= 4 {
                ranked.push((n, word));
            }
        }
        ranked.sort_by_key(|v| std::cmp::Reverse(v.0));
        for (_, word) in ranked.into_iter().take(2) {
            out.append(word)?;
        }
        Ok(out)
    }

    #[staticmethod]
    fn route_label(network: &Obj<'_>, reference: &Obj<'_>) -> PyResult<String> {
        route_label(
            network.py(),
            or_empty(network)?.str()?.to_str()?,
            or_empty(reference)?.str()?.to_str()?,
        )
    }
    #[staticmethod]
    fn road_route(routes_txt: &Obj<'_>) -> PyResult<String> {
        road_route(routes_txt)
    }
    #[staticmethod]
    fn nearest_street(
        roads: &Obj<'_>,
        lat: f64,
        lon: f64,
        max_m: f64,
        routes: &Obj<'_>,
    ) -> PyResult<String> {
        nearest(roads, RoadView::new(Location(lat, lon)), max_m, routes)
    }
}

fn length(n: usize, limit: isize) -> usize {
    if limit < 0 {
        n.saturating_sub(limit.unsigned_abs())
    } else {
        limit as usize
    }
}
fn route_label(py: Python<'_>, net: &str, reference: &str) -> PyResult<String> {
    let net = net.to_lowercase();
    let r = reference.trim_matches(|c: char| c.is_whitespace() || matches!(c, '\u{1c}'..='\u{1f}'));
    if r.is_empty() {
        return Ok(String::new());
    }
    match net.as_str() {
        "us:i" => return Ok(format!("I-{r}")),
        "us:us" => return Ok(format!("US {r}")),
        _ => {}
    }
    if let Some(state) = net.strip_prefix("us:") {
        if state.chars().count() == 2
            && PyString::new(py, state)
                .call_method0(intern!(py, "isalpha"))?
                .is_truthy()?
        {
            return Ok(format!("{} {r}", state.to_uppercase()));
        }
    }
    Ok(r.to_owned())
}
fn road_route(s: &Obj<'_>) -> PyResult<String> {
    if !s.is_truthy()? {
        return Ok(String::new());
    }
    match core::road_route(s.str()?.to_str()?) {
        Some((net, num)) => route_label(s.py(), net, num),
        None => Ok(String::new()),
    }
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("GEOCODE_RANKING_ABI", 1)?;
    m.add_class::<GeocodeRanking>()
}

fn road_distances(f: &Obj<'_>, n: usize, view: &RoadView, asarray: &Obj<'_>) -> PyResult<Vec<f64>> {
    let py = f.py();
    let offset = |key: &str| -> PyResult<PyReadonlyArray1<i64>> {
        Ok(asarray
            .call1((f.getattr(key)?, "int64"))?
            .extract::<PyReadonlyArray1<i64>>()?)
    };
    let parts = offset("part_off")?;
    let rings = offset("ring_off")?;
    let coords = offset("coord_off")?;
    let points = asarray
        .call1((f.getattr("lonlat")?, py.get_type::<PyFloat>()))?
        .extract::<PyReadonlyArray2<f64>>()?;
    let (p, r, c, a) = (
        parts.as_array(),
        rings.as_array(),
        coords.as_array(),
        points.as_array(),
    );
    let scan = || {
        if p.len() <= n || a.ncols() < 2 {
            return None;
        }
        let mut d = Vec::with_capacity(n);
        let index = |i: usize| -> Option<usize> {
            let ring = *r.get(p[i] as usize)?;
            let offset = *c.get(ring as usize)? as usize;
            (offset <= a.nrows()).then_some(offset)
        };
        let mut start = index(0)?;
        for i in 0..n {
            let end = index(i + 1)?;
            d.push(view.distance((start..end).map(|j| (a[[j, 0]], a[[j, 1]]))));
            start = end;
        }
        Some(d)
    };
    let result = if n >= 64 { py.detach(scan) } else { scan() };
    result.ok_or_else(|| PyValueError::new_err("invalid nearest-street geometry offsets"))
}

fn nearest(
    roads: &Obj<'_>,
    view: RoadView,
    mut distance: f64,
    routes: &Obj<'_>,
) -> PyResult<String> {
    let py = roads.py();
    let asarray = py.import("numpy")?.getattr("asarray")?;
    let use_routes = routes.is_truthy()?;
    let mut best = String::new();
    for item in roads.try_iter()? {
        let f = item?;
        if f.is_none() {
            continue;
        }
        let n = f.getattr(intern!(py, "kind"))?.len()?;
        if n == 0 {
            continue;
        }
        let a = f.getattr(intern!(py, "attrs"))?;
        let attrs = a.cast::<PyDict>()?;
        let names = get(attrs, "name")?;
        let classes = get(attrs, "class")?;
        let ids = if use_routes && f.hasattr(intern!(py, "ids"))? {
            f.getattr(intern!(py, "ids"))?
        } else {
            py.None().into_bound(py)
        };
        if names.is_none() && ids.is_none() {
            continue;
        }
        // Decode names and route memberships only for roads that could
        // beat the current result. Equal distances keep the first road.
        for (i, d) in road_distances(&f, n, &view, &asarray)?
            .into_iter()
            .enumerate()
        {
            if !(d < distance) {
                continue;
            }
            let mut name = if names.is_none() {
                String::new()
            } else {
                names.get_item(i)?.str()?.extract::<String>()?
            };
            if matches!(name.as_str(), "None" | "nan") {
                name.clear();
            }
            let number = if ids.is_none() {
                String::new()
            } else {
                road_route(&routes.call_method1(intern!(py, "get"), (ids.get_item(i)?.str()?,))?)?
            };
            let first = !number.is_empty()
                && !classes.is_none()
                && matches!(classes.get_item(i)?.str()?.to_str()?, "motorway" | "trunk");
            let label = if first || name.is_empty() {
                number
            } else {
                name
            };
            if !label.is_empty() {
                best = label;
                distance = d;
            }
        }
    }
    Ok(best)
}
