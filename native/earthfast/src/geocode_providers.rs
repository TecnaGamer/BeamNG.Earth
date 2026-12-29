//! Stateless map search providers. geocode.py still owns fetching, limits
//! and caching. Work only with response objects and never modify their rows.
mod core;
use crate::roadnet::pyfloat::py_round;
use pyo3::{
    exceptions::{PyIndexError, PyKeyError, PyTypeError, PyValueError},
    intern,
    prelude::*,
    types::{PyDict, PyFloat, PyInt, PyList, PyString},
};
type Obj<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

// Reuse the same keys for every returned row. Unrecognized keys (such
// as Wikidata item IDs) are transient and never added to the intern table.
fn field<'py>(py: Python<'py>, s: &str) -> Bound<'py, PyString> {
    macro_rules! keys {
        ($($key:literal),+) => {
            match s { $($key=>intern!(py,$key).clone(),)+ _=>PyString::new(py,s) }
        }
    }
    keys!(
        "name",
        "country",
        "city",
        "state",
        "type",
        "display_name",
        "road",
        "house_number",
        "address",
        "importance",
        "street",
        "district",
        "county",
        "housenumber",
        "properties",
        "osm_value",
        "tags",
        "center",
        "addr:country",
        "name:en",
        "value"
    )
}

fn get<'py>(d: &Dict<'py>, k: &str) -> PyResult<Obj<'py>> {
    Ok(d.get_item(field(d.py(), k))?
        .unwrap_or_else(|| d.py().None().into_bound(d.py())))
}
fn dict<'py>(obj: &Obj<'py>) -> PyResult<Dict<'py>> {
    if !obj.is_truthy()? {
        return Ok(PyDict::new(obj.py()));
    }
    Ok(obj.cast::<PyDict>()?.clone())
}
fn child<'py>(d: &Dict<'py>, k: &str) -> PyResult<Dict<'py>> {
    dict(&get(d, k)?)
}
fn list<'py>(d: &Dict<'py>, k: &str) -> PyResult<List<'py>> {
    let v = get(d, k)?;
    if !v.is_truthy()? {
        return Ok(PyList::empty(d.py()));
    }
    Ok(v.cast_into::<PyList>()?)
}
fn text(d: &Dict<'_>, key: &str) -> PyResult<String> {
    if let Some(v) = d.get_item(field(d.py(), key))? {
        if v.is_truthy()? {
            // (a name sent as a number is its text, as str() made it)
            return Ok(v.str()?.to_str()?.to_owned());
        }
    }
    Ok(String::new())
}
fn first(d: &Dict<'_>, keys: &[&str]) -> PyResult<String> {
    for k in keys {
        let val = text(d, k)?;
        if !val.is_empty() {
            return Ok(val);
        }
    }
    Ok(String::new())
}
fn float(v: &Obj<'_>) -> PyResult<f64> {
    // Decimal coordinates in Nominatim responses are usually ASCII strings.
    // Rust and CPython both round decimal to the nearest binary64. Less
    // usual Python input (Unicode digits, underscores) uses float itself.
    if let Ok(s) = v.cast::<PyString>() {
        if let Ok(x) = s.to_str()?.parse::<f64>() {
            return Ok(x);
        }
    }
    if v.is_instance_of::<PyFloat>() || v.is_instance_of::<PyInt>() {
        v.extract()
    } else {
        v.py().get_type::<PyFloat>().call1((v,))?.extract()
    }
}
fn bias(lat: Option<&Obj<'_>>, lon: Option<&Obj<'_>>) -> PyResult<Option<(f64, f64)>> {
    match lat.zip(lon) {
        Some((lat, lon)) => Ok(Some((float(lat)?, float(lon)?))),
        None => Ok(None),
    }
}
fn bounds(bbox: Option<&Obj<'_>>) -> PyResult<Option<core::Bounds>> {
    let Some(boxed) = bbox else { return Ok(None) };
    if !boxed.is_truthy()? {
        return Ok(None);
    }
    let fields: Vec<_> = boxed
        .try_iter()?
        .map(|v| v?.str()?.extract::<String>())
        .collect::<PyResult<_>>()?;
    let n = fields.len();
    fields.try_into().map(Some).map_err(|_| {
        PyValueError::new_err(if n < 4 {
            format!("not enough values to unpack (expected 4, got {n})")
        } else {
            "too many values to unpack (expected 4)".into()
        })
    })
}
fn pair(obj: &Obj<'_>, y: &str, x: &str) -> PyResult<(f64, f64)> {
    Ok((float(&obj.get_item(y)?)?, float(&obj.get_item(x)?)?))
}
fn valid<T>(py: Python<'_>, result: PyResult<T>) -> PyResult<Option<T>> {
    match result {
        Ok(v) => Ok(Some(v)),
        Err(e)
            if e.is_instance_of::<PyValueError>(py)
                || e.is_instance_of::<PyTypeError>(py)
                || e.is_instance_of::<PyKeyError>(py)
                || e.is_instance_of::<PyIndexError>(py) =>
        {
            Ok(None)
        }
        Err(e) => Err(e),
    }
}

fn row<'py>(
    py: Python<'py>,
    name: &str,
    detail: &str,
    kind: &str,
    (lat, lon): (f64, f64),
) -> PyResult<Dict<'py>> {
    let d = PyDict::new(py);
    d.set_item(intern!(d.py(), "name"), name)?;
    d.set_item(intern!(d.py(), "detail"), detail)?;
    d.set_item(intern!(d.py(), "kind"), kind)?;
    d.set_item(intern!(d.py(), "lat"), py_round(lat, 6))?;
    d.set_item(intern!(d.py(), "lon"), py_round(lon, 6))?;
    Ok(d)
}

fn photon(props: &Dict<'_>) -> PyResult<(String, String, String, String)> {
    let country = text(props, "country")?;
    let (name, detail) = core::photon_label(
        &text(props, "name")?,
        [&text(props, "housenumber")?, &text(props, "street")?],
        [
            &text(props, "city")?,
            &text(props, "district")?,
            &text(props, "county")?,
            &text(props, "state")?,
            &country,
        ],
    );
    Ok((name, detail, first(props, &["osm_value", "type"])?, country))
}

fn value<'py>(d: &Dict<'py>, key: &str) -> PyResult<Obj<'py>> {
    get(&child(d, key)?, "value")
}

fn category<'py>(
    cat: &Dict<'py>,
    name: &Obj<'py>,
    country: &str,
    coords: (f64, f64),
) -> PyResult<Option<Dict<'py>>> {
    let Ok(name) = name.cast::<PyString>() else {
        return Ok(None);
    };
    let name = core::trim(name.to_str()?);
    if name.is_empty() || !core::on_earth(coords.0, coords.1) {
        return Ok(None);
    }
    let r = row(
        cat.py(),
        name,
        country,
        cat.as_any().get_item("name")?.extract()?,
        coords,
    )?;
    r.set_item(intern!(r.py(), "country"), country)?;
    r.set_item(intern!(r.py(), "category"), true)?;
    r.set_item(intern!(r.py(), "unnamed"), false)?;
    Ok(Some(r))
}

#[pyclass(frozen, module = "earthfast")]
struct GeocodeProviders {
    languages: Vec<String>,
    photon: String,
    nominatim: String,
    wikidata: String,
    overpass: String,
    sparql: String,
    near: f64,
    radius: i64,
}

#[pymethods]
impl GeocodeProviders {
    #[new]
    fn new(
        languages: Vec<String>,
        photon: String,
        nominatim: String,
        wikidata: String,
        overpass: String,
        sparql: String,
        near: f64,
        radius: i64,
    ) -> Self {
        Self {
            languages,
            photon,
            nominatim,
            wikidata,
            overpass,
            sparql,
            near,
            radius,
        }
    }
    fn user_lang(&self, name: &str) -> String {
        core::locale(name)
    }
    fn wiki_langs(&self, country: &str, user: &str) -> Vec<String> {
        core::wiki_langs(country, user, &self.languages)
            .into_iter()
            .map(str::to_owned)
            .collect()
    }
    fn url(
        &self,
        q: &str,
        lat: Option<&Obj<'_>>,
        lon: Option<&Obj<'_>>,
        limit: &str,
        lang: &str,
    ) -> PyResult<String> {
        Ok(core::photon(&self.photon, q, limit, lang, bias(lat, lon)?))
    }
    fn nominatim_url(
        &self,
        q: &str,
        lat: Option<&Obj<'_>>,
        lon: Option<&Obj<'_>>,
        limit: &str,
        lang: &str,
        near: bool,
    ) -> PyResult<String> {
        Ok(core::nominatim(
            &self.nominatim,
            q,
            limit,
            lang,
            bias(lat, lon)?,
            near.then_some(self.near),
        ))
    }
    fn wikipedia_url(&self, q: &str, lang: &str, limit: &str) -> String {
        core::wikipedia(q, lang, limit)
    }
    fn wikidata_search_url(&self, q: &str, lang: &str) -> String {
        core::wikidata_search(&self.wikidata, q, lang)
    }
    fn wikidata_items_url(&self, ids: Vec<String>, lang: &str) -> String {
        core::wikidata_items(&self.wikidata, &ids, lang)
    }

    #[pyo3(signature=(cat,lat,lon,bbox=None))]
    fn category_overpass_url(
        &self,
        cat: &Dict<'_>,
        lat: f64,
        lon: f64,
        bbox: Option<&Obj<'_>>,
    ) -> PyResult<String> {
        let radius = match cat.get_item("radius_m")? {
            Some(v) => v.str()?.extract()?,
            None => self.radius.to_string(),
        };
        Ok(core::overpass(
            &self.overpass,
            &cat.as_any().get_item("osm")?.extract::<Vec<String>>()?,
            &radius,
            lat,
            lon,
            bounds(bbox)?,
        ))
    }
    #[pyo3(signature=(cat,bbox=None))]
    fn category_wikidata_url(&self, cat: &Dict<'_>, bbox: Option<&Obj<'_>>) -> PyResult<String> {
        let classes = cat.as_any().get_item("classes")?.extract::<Vec<String>>()?;
        let exclude = cat
            .get_item("exclude_classes")?
            .map(|v| v.extract::<Vec<String>>())
            .transpose()?
            .unwrap_or_default();
        Ok(core::sparql(
            &self.sparql,
            &classes,
            &exclude,
            bounds(bbox)?,
        ))
    }

    fn label(&self, props: &Obj<'_>) -> PyResult<(String, String, String)> {
        let (name, detail, kind, _) = photon(&dict(props)?)?;
        Ok((name, detail, kind))
    }

    #[pyo3(signature=(data,*,ranked=false))]
    fn parse<'py>(&self, data: &Obj<'py>, ranked: bool) -> PyResult<List<'py>> {
        let py = data.py();
        let out = PyList::empty(py);
        for f in list(&dict(data)?, "features")?.iter() {
            let coords = (|| {
                let c = f
                    .get_item(intern!(py, "geometry"))?
                    .get_item(intern!(py, "coordinates"))?;
                Ok((float(&c.get_item(1)?)?, float(&c.get_item(0)?)?))
            })();
            let Some((lat, lon)) = valid(py, coords)? else {
                continue;
            };
            if !core::on_earth(lat, lon) {
                continue;
            }
            let (name, detail, kind, country) = photon(&child(f.cast::<PyDict>()?, "properties")?)?;
            let r = row(py, &name, &detail, &kind, (lat, lon))?;
            r.set_item(intern!(r.py(), "country"), country)?;
            if ranked {
                r.set_item(intern!(r.py(), "rank"), out.len() + 1)?;
            }
            out.append(r)?;
        }
        Ok(out)
    }

    fn parse_nominatim<'py>(&self, data: &Obj<'py>) -> PyResult<List<'py>> {
        let py = data.py();
        let out = PyList::empty(py);
        let Ok(results) = data.cast::<PyList>() else {
            return Ok(out);
        };
        for (i, record) in results.iter().enumerate() {
            let Some(coords) = valid(py, pair(&record, "lat", "lon"))? else {
                continue;
            };
            let d = record.cast::<PyDict>()?;
            let a = child(d, "address")?;
            let country = text(&a, "country")?;
            let display = text(d, "display_name")?;
            let (name, detail) = core::nominatim_label(
                &text(d, "name")?,
                &display,
                [&text(&a, "road")?, &text(&a, "house_number")?],
                [
                    &first(&a, &["city", "town", "village", "hamlet", "municipality"])?,
                    &text(&a, "state")?,
                    &country,
                ],
            );
            let r = row(
                py,
                &name,
                &detail,
                &first(d, &["type", "category"])?,
                coords,
            )?;
            r.set_item(intern!(r.py(), "rank"), i + 1)?;
            r.set_item(intern!(r.py(), "importance"), get(d, "importance")?)?;
            r.set_item(intern!(r.py(), "country"), country)?;
            r.set_item(intern!(r.py(), "where"), display)?;
            out.append(r)?;
        }
        Ok(out)
    }

    fn parse_wikipedia<'py>(&self, data: &Obj<'py>) -> PyResult<List<'py>> {
        let py = data.py();
        let out = PyList::empty(py);
        let mut pages = Vec::new();
        for page in list(&child(&dict(data)?, "query")?, "pages")?.iter() {
            let p = page.cast_into::<PyDict>()?;
            let index = p
                .get_item("index")?
                .map(|i| i.extract::<f64>())
                .transpose()?
                .unwrap_or(99.);
            pages.push((index, p));
        }
        pages.sort_by(|a, b| a.0.total_cmp(&b.0));
        for (_, p) in pages {
            let c = list(&p, "coordinates")?;
            if c.is_empty() {
                continue;
            }
            let point = c.get_item(0)?;
            if !point.is_truthy()? {
                continue;
            }
            if let Some(globe) = point.cast::<PyDict>()?.get_item("globe")? {
                if !globe.eq("earth")? {
                    continue;
                }
            }
            let Some(coords) = valid(py, pair(&point, "lat", "lon"))? else {
                continue;
            };
            let name = text(&p, "title")?;
            let r = row(
                py,
                if name.is_empty() { "?" } else { &name },
                &text(&p, "description")?,
                "wikipedia",
                coords,
            )?;
            if let Some(rank) = p.get_item("index")? {
                r.set_item(intern!(r.py(), "rank"), rank)?;
            } else {
                r.set_item(intern!(r.py(), "rank"), 9)?;
            }
            out.append(r)?;
        }
        Ok(out)
    }

    fn wikidata_ids(&self, data: &Obj<'_>) -> PyResult<Vec<String>> {
        let mut ids = Vec::new();
        for hit in list(&dict(data)?, "search")?.iter() {
            let id = get(hit.cast::<PyDict>()?, "id")?;
            if id.is_truthy()? {
                ids.push(id.str()?.extract()?)
            }
        }
        Ok(ids)
    }
    fn parse_wikidata<'py>(
        &self,
        data: &Obj<'py>,
        ids: Vec<String>,
        lang: &str,
    ) -> PyResult<List<'py>> {
        let py = data.py();
        let out = PyList::empty(py);
        let entities = child(&dict(data)?, "entities")?;
        for (i, id) in ids.iter().enumerate() {
            let e = child(&entities, id)?;
            let coordinate = (|| {
                let v = e
                    .as_any()
                    .get_item("claims")?
                    .get_item("P625")?
                    .get_item(0)?
                    .get_item("mainsnak")?
                    .get_item("datavalue")?
                    .get_item("value")?;
                if !get(v.cast::<PyDict>()?, "globe")?
                    .str()?
                    .to_str()?
                    .ends_with("/Q2")
                {
                    return Ok(None);
                }
                pair(&v, "latitude", "longitude").map(Some)
            })();
            let Some(Some(coords)) = valid(py, coordinate)? else {
                continue;
            };
            let localized = |field: &str| -> PyResult<String> {
                let values = child(&e, field)?;
                let preferred = get(&values, lang)?;
                let item = if preferred.is_truthy()? {
                    dict(&preferred)?
                } else {
                    child(&values, "en")?
                };
                text(&item, "value")
            };
            let name = localized("labels")?;
            if name.is_empty() {
                continue;
            }
            let r = row(py, &name, &localized("descriptions")?, "wikidata", coords)?;
            r.set_item(intern!(r.py(), "rank"), i + 1)?;
            out.append(r)?;
        }
        Ok(out)
    }

    fn category_result<'py>(
        &self,
        name: &Obj<'py>,
        cat: &Dict<'py>,
        lat: &Obj<'py>,
        lon: &Obj<'py>,
        country: &str,
        extra: &Dict<'py>,
    ) -> PyResult<Option<Dict<'py>>> {
        let Some(coords) = valid(cat.py(), (|| Ok((float(lat)?, float(lon)?)))())? else {
            return Ok(None);
        };
        let Some(r) = category(cat, name, country, coords)? else {
            return Ok(None);
        };
        for (k, v) in extra.iter() {
            if r.contains(&k)? {
                return Err(PyTypeError::new_err(format!(
                    "dict() got multiple values for keyword argument '{}'",
                    k.str()?
                )));
            }
            r.set_item(k, v)?;
        }
        Ok(Some(r))
    }

    fn parse_category_overpass<'py>(
        &self,
        data: &Dict<'py>,
        cat: &Dict<'py>,
    ) -> PyResult<List<'py>> {
        // A timeout can include partial elements. Do not cache these as a complete answer.
        if get(data, "remark")?.is_truthy()? {
            return Err(PyValueError::new_err(
                "Overpass did not complete the category search",
            ));
        }
        let py = data.py();
        let out = PyList::empty(py);
        for element in list(data, "elements")?.iter() {
            let d = element.cast::<PyDict>()?;
            let center = get(d, "center")?;
            let center = if center.is_truthy()? {
                &center
            } else {
                &element
            };
            let Some(coords) = valid(py, pair(center, "lat", "lon"))? else {
                continue;
            };
            let tags = child(d, "tags")?;
            let en = get(&tags, "name:en")?;
            let name = if en.is_truthy()? {
                en
            } else {
                get(&tags, "name")?
            };
            let country = first(&tags, &["addr:country", "is_in:country"])?;
            if let Some(r) = category(cat, &name, &country, coords)? {
                r.set_item(intern!(r.py(), "source"), "overpass")?;
                out.append(r)?;
            }
        }
        Ok(out)
    }

    fn parse_category_wikidata<'py>(
        &self,
        data: &Dict<'py>,
        cat: &Dict<'py>,
    ) -> PyResult<List<'py>> {
        let py = data.py();
        let out = PyList::empty(py);
        for binding in list(&child(data, "results")?, "bindings")?.iter() {
            let b = binding.cast::<PyDict>()?;
            let coord = text(&child(b, "coord")?, "value")?;
            let Some((lat, lon)) = core::point(&coord) else {
                continue;
            };
            let links = child(b, "links")?
                .get_item("value")?
                .unwrap_or_else(|| PyInt::new(py, 0).into_any());
            let Some(links) = valid(py, py.get_type::<PyInt>().call1((links,)))? else {
                continue;
            };
            let name = value(b, "itemLabel")?;
            if !name.is_truthy()? {
                continue;
            }
            if let Some(code) = name.extract::<&str>()?.strip_prefix('Q') {
                if !code.is_empty()
                    && PyString::new(py, code)
                        .call_method0("isdecimal")?
                        .is_truthy()?
                {
                    continue;
                }
            }
            let coords = (|| {
                Ok((
                    float(PyString::new(py, lat).as_any())?,
                    float(PyString::new(py, lon).as_any())?,
                ))
            })();
            let Some(coords) = valid(py, coords)? else {
                continue;
            };
            let country = text(&child(b, "countryLabel")?, "value")?;
            if let Some(r) = category(cat, &name, &country, coords)? {
                r.set_item(intern!(r.py(), "source"), "wikidata")?;
                r.set_item(intern!(r.py(), "links"), links)?;
                out.append(r)?;
            }
        }
        Ok(out)
    }
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("GEOCODE_PROVIDERS_ABI", 1)?;
    m.add_class::<GeocodeProviders>()
}
