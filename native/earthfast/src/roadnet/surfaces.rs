//! Road surfaces from the map's values (roads.surface_token, roads.surface_kind, roads._map_surface_values and
//! _spec_inputs' surface columns), byte for byte the Python they replaced.

use std::collections::{BTreeMap, BTreeSet};

use numpy::{IntoPyArray, PyArray1};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};

use super::pyobj::{items, lower_is, py_str, py_strip};
use super::pyobj::CArr1;

/// Python's str.lower() of s: ASCII by itself, anything else by CPython's own (its Unicode tables and special
/// casing: the token is an output, Spec.surf).
fn py_lower(py: Python<'_>, s: &str) -> PyResult<String> {
    if s.is_ascii() {
        return Ok(s.to_ascii_lowercase());
    }
    PyString::new(py, s).call_method0("lower")?.extract::<String>()
}

/// roads.surface_token of a value's str(): lower-cased, the part before the first ";", then before the first ":",
/// stripped.
fn token_of(py: Python<'_>, s: &str) -> PyResult<String> {
    let low = py_lower(py, s)?;
    let a = low.split(';').next().unwrap_or("");
    let b = a.split(':').next().unwrap_or("");
    Ok(py_strip(b).to_owned())
}

/// The kinds' codes (roads._KINDS): paved, cobble, gravel, dirt.
const PAVED: i8 = 0;
const COBBLE: i8 = 1;
const GRAVEL: i8 = 2;
const DIRT: i8 = 3;
const KINDS: [&str; 4] = ["paved", "cobble", "gravel", "dirt"];

/// roads' surface sets and STYLE's paved flags, made once per process (roads._surface_rules).
#[pyclass(frozen, module = "earthfast")]
pub struct SurfaceRules {
    paved: BTreeSet<String>,
    cobble: BTreeSet<String>,
    gravel: BTreeSet<String>,
    unpaved: BTreeSet<String>,
    style_paved: BTreeMap<String, bool>,
    unknown_paved: bool,
}

impl SurfaceRules {
    fn style_kind(&self, cls: Option<&str>) -> i8 {
        let paved = cls.and_then(|c| self.style_paved.get(c).copied()).unwrap_or(self.unknown_paved);
        if paved { PAVED } else { DIRT }
    }

    /// roads.surface_kind(cls, surface) given surface's token (None: no value).
    fn kind_of_token(&self, cls: Option<&str>, tok: Option<&str>) -> i8 {
        if let Some(s) = tok {
            if self.paved.contains(s) {
                return PAVED;
            }
            if self.cobble.contains(s) {
                return COBBLE;
            }
            if self.gravel.contains(s) {
                return GRAVEL;
            }
            if s == "unpaved" && cls != Some("track") {
                return GRAVEL;
            }
            if self.unpaved.contains(s) {
                return DIRT;
            }
        }
        self.style_kind(cls)
    }
}

fn opt_str(v: &Bound<'_, PyAny>) -> PyResult<Option<String>> {
    if v.is_none() { Ok(None) } else { Ok(Some(py_str(v)?)) }
}

/// Surface tokens in order of first appearance (_spec_inputs' token()).
#[derive(Default)]
struct Tokens {
    list: Vec<String>,
    at: BTreeMap<String, i32>,
}

impl Tokens {
    fn index(&mut self, t: &str) -> i32 {
        if let Some(&k) = self.at.get(t) {
            return k;
        }
        let k = self.list.len() as i32;
        self.at.insert(t.to_owned(), k);
        self.list.push(t.to_owned());
        k
    }
}

#[pymethods]
impl SurfaceRules {
    /// Pick the longest surface outside the joined way, in map order.
    fn merged_surface<'py>(&self, py: Python<'py>, cls: &str, osm: &Bound<'py, PyAny>, own: Vec<(f64, f64)>,
                           rules: Vec<(Bound<'py, PyAny>, f64, f64)>, rock: BTreeSet<String>, grass: BTreeSet<String>)
                           -> PyResult<Bound<'py, PyAny>> {
        let looks = SurfaceLooks { rules: self, rock, grass, sum: py.import("builtins")?.getattr("sum")? };
        Ok(match looks.replacement(cls, &py_str(osm)?, &own, rules)? {
            Some(v) => PyString::new(py, &v).into_any(),
            None => osm.clone(),
        })
    }

    #[pyo3(signature = (col, records, classes, ways, surfaces, rock, grass))]
    fn osm_surface_column<'py>(&self, py: Python<'py>, col: Bound<'py, PyAny>, records: Bound<'py, PyAny>,
                               classes: Option<&Bound<'py, PyAny>>, ways: Bound<'py, PyAny>, surfaces: Bound<'py, PyAny>,
                               rock: BTreeSet<String>, grass: BTreeSet<String>) -> PyResult<Bound<'py, PyAny>> {
        if col.is_none() || records.is_none() || ways.is_none() || ways.getattr("feature")?.len()? == 0
            || surfaces.is_none() || surfaces.getattr("feature")?.len()? == 0 {
            return Ok(col);
        }
        let looks = SurfaceLooks { rules: self, rock, grass, sum: py.import("builtins")?.getattr("sum")? };
        let mut values: Option<Vec<String>> = None;
        let n = col.len()? as i64;
        let np = py.import("numpy")?;
        let feature = np.call_method1("asarray", (ways.getattr("feature")?, np.getattr("int64")?))?
            .call_method0("tolist")?.extract::<Vec<i64>>()?;
        let indices: BTreeSet<i64> = feature.into_iter().collect();
        for i in indices {
            if i >= n { continue; }
            let s = py_str(&col.get_item(i)?)?;
            let osm = py_strip(&s);
            if missing_text(osm) { continue; }
            let record = py_str(&records.get_item(i)?)?;
            let ways: Vec<(Bound<'_, PyAny>, f64, f64)> = ways.call_method1("for_feature", (i,))?.extract()?;
            let mut own = Vec::new();
            for (way, a, b) in ways {
                if py_str(&way)? == record { own.push((a, b)); }
            }
            let rules = surfaces.call_method1("for_feature", (i,))?.extract::<Vec<_>>()?;
            if own.is_empty() || rules.is_empty() { continue; }
            let cls = match classes { Some(c) => py_str(&c.get_item(i)?)?, None => "unknown".to_owned() };
            if let Some(v) = looks.replacement(&cls, osm, &own, rules)? {
                if values.is_none() {
                    values = Some(col.call_method0("tolist")?.try_iter()?.map(|x| py_str(&x?)).collect::<PyResult<_>>()?);
                }
                let index = if i < 0 { n + i } else { i } as usize; // col[i] already checked the bounds
                values.as_mut().unwrap()[index] = v;
            }
        }
        match values {
            None => Ok(col),
            Some(v) => crate::textcol::text_column(py, PyList::new(py, v)?.into_any()),
        }
    }

    /// Select surfaced minor roads in feature order. Lengths are fetched only for these indices.
    #[pyo3(signature = (ids, classes, names, values, regional))]
    fn regional_rows<'py>(&self, py: Python<'py>, ids: &Bound<'py, PyAny>,
                          classes: Option<&Bound<'py, PyAny>>, names: Option<&Bound<'py, PyAny>>,
                          values: Option<&Bound<'py, PyList>>, regional: BTreeSet<String>)
                          -> PyResult<(Vec<String>, Vec<String>, Bound<'py, PyArray1<i64>>, Vec<bool>, Vec<String>)> {
        let mut fids = Vec::new();
        let mut kinds = Vec::new();
        let mut indices = Vec::new();
        let mut unpaved = Vec::new();
        let mut keys = Vec::new();
        if let (Some(classes), Some(values)) = (classes, values) {
            let classes = if classes.hasattr("tolist")? { classes.call_method0("tolist")? } else { classes.clone() };
            for (i, c) in classes.try_iter()?.enumerate() {
                let c = py_str(&c?)?;
                if !regional.contains(&c) { continue; }
                let value = values.get_item(i)?;
                if value.is_none() { continue; }
                let fid = py_str(&ids.get_item(i)?)?;
                let name = match names {
                    Some(col) => opt_str(&col.get_item(i)?)?.unwrap_or_default(),
                    None => String::new(),
                };
                let name = py_strip(&name);
                keys.push(if name.is_empty() || name == "None" || name == "nan" {
                    format!("i:{fid}")
                } else {
                    format!("n:{name}")
                });
                let token = token_of(py, &py_str(&value)?)?;
                unpaved.push(matches!(self.kind_of_token(Some(&c), Some(&token)), GRAVEL | DIRT));
                fids.push(fid);
                kinds.push(c);
                indices.push(i as i64);
            }
        }
        Ok((fids, kinds, indices.into_pyarray(py), unpaved, keys))
    }

    /// SurfaceRules(paved, cobble (with its aliases), gravel, unpaved, {class: paved}, unknown paved).
    #[new]
    fn new(paved: Vec<String>, cobble: Vec<String>, gravel: Vec<String>, unpaved: Vec<String>,
           style_paved: BTreeMap<String, bool>, unknown_paved: bool) -> Self {
        SurfaceRules {
            paved: paved.into_iter().collect(),
            cobble: cobble.into_iter().collect(),
            gravel: gravel.into_iter().collect(),
            unpaved: unpaved.into_iter().collect(),
            style_paved,
            unknown_paved,
        }
    }

    /// roads.surface_token(surface): None for None.
    fn token(&self, py: Python<'_>, surface: &Bound<'_, PyAny>) -> PyResult<Option<String>> {
        match opt_str(surface)? {
            None => Ok(None),
            Some(s) => Ok(Some(token_of(py, &s)?)),
        }
    }

    /// roads.surface_kind(cls, surface): "paved", "cobble", "gravel" or "dirt" (cls: STYLE's class, another or None
    /// as "unknown").
    fn kind(&self, py: Python<'_>, cls: &Bound<'_, PyAny>, surface: &Bound<'_, PyAny>) -> PyResult<&'static str> {
        let t = match opt_str(surface)? {
            None => None,
            Some(s) => Some(token_of(py, &s)?),
        };
        if let Ok(c) = cls.cast_exact::<PyString>() {
            return Ok(KINDS[self.kind_of_token(Some(c.to_str()?), t.as_deref()) as usize]);
        }
        // (any other class value as the Python asked it, at its own points: `cls != "track"` its rich comparison,
        // STYLE.get(cls) a dict's lookup, its hash and ==; a str subclass's __str__ is never asked: Codex round 2 on
        // ec3397ee)
        if let Some(s) = t.as_deref() {
            if self.paved.contains(s) {
                return Ok(KINDS[PAVED as usize]);
            }
            if self.cobble.contains(s) {
                return Ok(KINDS[COBBLE as usize]);
            }
            if self.gravel.contains(s) {
                return Ok(KINDS[GRAVEL as usize]);
            }
            if s == "unpaved" && cls.ne("track")? {
                return Ok(KINDS[GRAVEL as usize]);
            }
            if self.unpaved.contains(s) {
                return Ok(KINDS[DIRT as usize]);
            }
        }
        let style = pyo3::types::PyDict::new(py);
        for (k, v) in &self.style_paved {
            style.set_item(k, *v)?;
        }
        let paved = match style.get_item(cls)? {
            Some(v) => v.is_truthy()?,
            None => self.unknown_paved,
        };
        Ok(KINDS[if paved { PAVED } else { DIRT } as usize])
    }

    /// _spec_inputs' surface columns: {"skind" int8 (surface_kind of each class and value), "stok" int32 (its token's
    /// index in "tokens", -1 for no value), "reg_pre" bool (the regional gravel rule may decide it: REGIONAL_ON, no
    /// value, a REGIONAL_CLASSES class, no mapped lanes, no good smoothness, no paved photo verdict), "tokens" (in
    /// order of first appearance)}. vals: each feature's value (None: none); verdicts: the aerial's [(feature,
    /// verdict)] (roadsurf.layer_verdicts) on the roads with no value: unpaved -> "gravel" (a track stays as it is),
    /// another -> a paved photo verdict ("asphalt" for a track).
    #[pyo3(signature = (cls, vals, verdicts, unpaved, osm_lanes, good, regional_on, regional))]
    #[allow(clippy::too_many_arguments)]
    fn spec_surfaces<'py>(&self, py: Python<'py>, cls: Vec<String>, vals: Bound<'py, PyList>,
                          verdicts: Vec<(usize, i64)>, unpaved: i64, osm_lanes: CArr1<'py, f64>,
                          good: CArr1<'py, bool>, regional_on: bool, regional: Vec<String>)
                          -> PyResult<Bound<'py, PyDict>> {
        let n = cls.len();
        let (lanes, good) = (osm_lanes.as_slice()?, good.as_slice()?);
        let mut vals: Vec<Option<String>> = vals.iter().map(|v| opt_str(&v)).collect::<PyResult<_>>()?;
        // (reg_pre is np.fromiter(..., n) & np.isnan(osm_lanes) & ~good & ~photo_paved: numpy broadcasting, below)
        if vals.len() != n {
            return Err(pyo3::exceptions::PyValueError::new_err("spec_surfaces: columns of other lengths"));
        }
        let mut photo = vec![false; n];
        for &(i, v) in &verdicts {
            if i >= n {
                return Err(pyo3::exceptions::PyIndexError::new_err("spec_surfaces: a verdict past the layer"));
            }
            if vals[i].is_some() {
                continue;
            }
            if v == unpaved {
                if cls[i] != "track" {
                    vals[i] = Some("gravel".to_owned());
                }
            } else {
                photo[i] = true;
                if cls[i] == "track" {
                    vals[i] = Some("asphalt".to_owned());
                }
            }
        }
        let regional: BTreeSet<String> = regional.into_iter().collect();
        let mut tokens = Tokens::default();
        let mut toks: Vec<Option<String>> = Vec::with_capacity(n);
        for v in &vals {
            toks.push(match v {
                None => None,
                Some(s) => Some(token_of(py, s)?),
            });
        }
        let skind: Vec<i8> = (0..n).map(|i| self.kind_of_token(Some(&cls[i]), toks[i].as_deref())).collect();
        let stok: Vec<i32> = toks.iter().map(|t| t.as_deref().map_or(-1, |t| tokens.index(t))).collect();
        // (numpy's broadcasting of the four operands, in order: equal lengths, or one of them 1 (which may stretch to
        // any length, 0 too); another pair is numpy's ValueError)
        let mut len = n;
        for k in [lanes.len(), good.len(), n] {
            if k == len || k == 1 {
                continue;
            }
            if len == 1 {
                len = k;
                continue;
            }
            return Err(pyo3::exceptions::PyValueError::new_err(format!(
                "operands could not be broadcast together with shapes ({len},) ({k},)")));
        }
        let at = |l: usize, i: usize| if l == 1 { 0 } else { i };
        let reg_pre: Vec<bool> = (0..len).map(|i| {
            let j = at(n, i);
            regional_on && vals[j].is_none() && regional.contains(&cls[j]) && lanes[at(lanes.len(), i)].is_nan()
                && !good[at(good.len(), i)] && !photo[j]
        }).collect();
        let d = PyDict::new(py);
        d.set_item("skind", skind.into_pyarray(py))?;
        d.set_item("stok", stok.into_pyarray(py))?;
        d.set_item("reg_pre", reg_pre.into_pyarray(py))?;
        d.set_item("tokens", PyList::new(py, tokens.list)?)?;
        Ok(d)
    }

    /// _spec_inputs' Swedish surface columns: (se_tag bool, se_kind int8, se_tok int32, tokens): each road in Sweden
    /// (sweden) with an OSM surface tag (osm_surface[j]: not None, "", "None" or "nan") has its own kind and token,
    /// its index in tokens (spec_surfaces' list, gaining the new ones in road order).
    fn sweden_surfaces<'py>(&self, py: Python<'py>, cls: Vec<String>, sweden: CArr1<'py, bool>,
                            osm_surface: Option<Bound<'py, PyAny>>, tokens: Vec<String>)
                            -> PyResult<(Bound<'py, PyArray1<bool>>, Bound<'py, PyArray1<i8>>,
                                         Bound<'py, PyArray1<i32>>, Bound<'py, PyList>)> {
        let se = sweden.as_slice()?;
        let n = se.len();
        let mut tok = Tokens::default();
        for t in &tokens {
            tok.index(t);
        }
        let mut se_tag = vec![false; n];
        let mut se_kind = vec![0i8; n];
        let mut se_tok = vec![-1i32; n];
        let stags = osm_surface.filter(|c| !c.is_none());
        for j in 0..n {
            if !se[j] {
                continue;
            }
            let Some(stags) = stags.as_ref() else { continue };
            let tag = stags.get_item(j)?;         // (stags[j], the column's own element: str() of a numpy scalar)
            if tag.is_none() {
                continue;
            }
            let tag = py_str(&tag)?;
            if tag.is_empty() || tag == "None" || tag == "nan" {
                continue;
            }
            let t = token_of(py, &tag)?;
            se_tag[j] = true;
            se_kind[j] = self.kind_of_token(cls.get(j).map(|c| c.as_str()), Some(&t));
            se_tok[j] = tok.index(&t);
        }
        Ok((se_tag.into_pyarray(py), se_kind.into_pyarray(py), se_tok.into_pyarray(py), PyList::new(py, tok.list)?))
    }
}

/// roads._map_surface_values: each feature's surface value: OpenStreetMap's surface (str(), stripped; not "", "nan"
/// or "none" in any case), else the surface rule's value covering the most of it (the table's own element, a numpy
/// str), else None.
#[pyfunction]
#[pyo3(signature = (n, osm_surface, table))]
pub fn map_surface_values<'py>(py: Python<'py>, n: usize, osm_surface: Option<Bound<'py, PyAny>>,
                               table: Option<Bound<'py, PyAny>>) -> PyResult<Bound<'py, PyList>> {
    let mut out: Vec<Option<Bound<'py, PyAny>>> = vec![None; n];
    if let Some(vals) = items(osm_surface.as_ref())? {
        for (i, v) in vals.iter().enumerate().take(n) {
            let s = py_str(v)?;
            let s = py_strip(&s);
            if !s.is_empty() && !lower_is(s, "nan") && !lower_is(s, "none") {
                out[i] = Some(PyString::new(py, s).into_any());
            }
        }
    }
    if let Some(t) = table.filter(|t| !t.is_none()) {
        if t.getattr("feature")?.len()? > 0 && n > 0 {
            let maj: CArr1<i64> = t.call_method1("majors", (n,))?.extract()?;
            let maj = maj.as_slice()?;
            let value = t.getattr("value")?;
            for i in 0..n {
                if maj[i] >= 0 && out[i].is_none() {
                    out[i] = Some(value.get_item(maj[i])?);
                }
            }
        }
    }
    PyList::new(py, out)
}

/// _spec_inputs' "aisle": the subclass rule's majority value is "parking_aisle" (==), for the roads in Sweden.
#[pyfunction]
pub fn aisles<'py>(py: Python<'py>, sweden: CArr1<'py, bool>, table: Option<Bound<'py, PyAny>>)
                   -> PyResult<Bound<'py, PyArray1<bool>>> {
    let se = sweden.as_slice()?;
    let n = se.len();
    let mut out = vec![false; n];
    if let Some(t) = table.filter(|t| !t.is_none()) {
        if t.getattr("feature")?.len()? > 0 && se.iter().any(|&b| b) {
            let maj: CArr1<i64> = t.call_method1("majors", (n,))?.extract()?;
            let maj = maj.as_slice()?;
            let value = t.getattr("value")?;
            let key = PyString::new(py, "parking_aisle");
            for j in 0..n {
                if se[j] && maj[j] >= 0 {
                    out[j] = value.get_item(maj[j])?.eq(&key)?;
                }
            }
        }
    }
    Ok(out.into_pyarray(py))
}

fn missing_text(value: &str) -> bool {
    value.is_empty() || lower_is(value, "nan") || lower_is(value, "none")
}

struct SurfaceLooks<'a, 'py> {
    rules: &'a SurfaceRules,
    rock: BTreeSet<String>,
    grass: BTreeSet<String>,
    sum: Bound<'py, PyAny>,
}

impl SurfaceLooks<'_, '_> {
    fn look(&self, cls: &str, token: &str) -> usize {
        if self.rock.contains(token) { 4 }
        else if self.grass.contains(token) { 5 }
        else { self.rules.kind_of_token(Some(cls), Some(token)) as usize }
    }

    // sum() changed its rounding in Python 3.12. Use the host sum for multiple terms.
    fn sum_ranges(&self, ranges: &[(f64, f64)], f: impl Fn(f64, f64) -> f64) -> PyResult<f64> {
        match ranges {
            [] => Ok(0.0),
            &[(a, b)] => Ok(0.0 + f(a, b)),
            _ => self.sum.call1((ranges.iter().map(|&(a, b)| f(a, b)).collect::<Vec<_>>(),))?.extract(),
        }
    }

    fn replacement(&self, cls: &str, osm: &str, own: &[(f64, f64)], rules: Vec<(Bound<'_, PyAny>, f64, f64)>)
                   -> PyResult<Option<String>> {
        let py = self.sum.py();
        let mine = self.look(cls, &token_of(py, osm)?);
        let mut order = vec![mine];
        let mut share = [0.0; 6];
        let mut best = [0.0; 6];
        let mut values: [Option<String>; 6] = Default::default();
        share[mine] = self.sum_ranges(own, |a, b| b - a)?;
        for (value, s, e) in rules {
            let text = py_str(&value)?;
            let v = py_strip(&text);
            if missing_text(v) || py_lower(py, v)? == "unknown" { continue; }
            let w = (e - s) - self.sum_ranges(own, |a,b| {
                let left = if a > s { a } else { s };
                let right = if b < e { b } else { e };
                (right - left).max(0.0)
            })?;
            if w <= 0.0 { continue; }
            let token = token_of(py, v)?;
            let look = if mine >= GRAVEL as usize && token == "unpaved" { mine } else { self.look(cls, &token) };
            if !order.contains(&look) { order.push(look); }
            share[look] += w;
            if w > best[look] {
                best[look] = w;
                values[look] = Some(v.to_owned());
            }
        }
        let mut winner = mine;
        for &look in &order[1..] {
            if share[look] > share[winner] { winner = look; }
        }
        Ok(if winner == mine { None } else { values[winner].take() })
    }
}

/// The share (0..1), by length, of the roads of `classes` that have a surface value at all; each id once, its first
/// copy. layers: (ids, classes, surface values or None, lengths m) of a cell and those round it. None without such roads.
#[pyfunction]
pub fn regional_tagged_share<'py>(layers: Vec<(Vec<String>, Vec<String>, Vec<Option<String>>, CArr1<'py, f64>)>,
                                  classes: BTreeSet<String>) -> PyResult<Option<f64>> {
    let mut rows = Vec::with_capacity(layers.len());
    for (ids, kinds, values, lens) in &layers {
        let lens = lens.as_slice()?;
        if kinds.len() != ids.len() || values.len() != ids.len() || lens.len() != ids.len() {
            return Err(pyo3::exceptions::PyValueError::new_err("regional_tagged_share: a value per feature"));
        }
        for i in 0..ids.len() {
            if classes.contains(&kinds[i]) {
                rows.push((ids[i].as_str(), values[i].is_some(), lens[i]));
            }
        }
    }
    Ok(tagged_share(rows.into_iter()))
}

fn tagged_share<'a>(rows: impl Iterator<Item = (&'a str, bool, f64)>) -> Option<f64> {
    let mut seen = std::collections::HashSet::new();
    let (mut tagged, mut all) = (0.0, 0.0);
    for (id, has, len) in rows {
        if !len.is_finite() || !seen.insert(id) {
            continue;
        }
        all += len;
        if has {
            tagged += len;
        }
    }
    (all > 0.0).then(|| tagged / all)
}

#[cfg(test)]
mod tagged_share_tests {
    use super::tagged_share;

    #[test]
    fn each_road_once_by_length() {
        let rows = [("a", true, 100.0), ("b", false, 300.0), ("a", true, 100.0), ("c", false, f64::NAN)];
        assert_eq!(tagged_share(rows.into_iter()), Some(0.25));
        assert_eq!(tagged_share([("a", true, 0.0)].into_iter()), None);
        assert_eq!(tagged_share(std::iter::empty()), None);
    }
}

/// Pool each feature's first copy. Keep both dictionaries' first-insertion order for
/// Python's built-in sum, including its version-specific float accumulation.
#[pyfunction]
pub fn regional_unpaved<'py>(py: Python<'py>, layers: Vec<(Vec<String>, Vec<String>, CArr1<'py, f64>, Vec<bool>, Vec<String>)>,
                             classes: Vec<String>, share: f64, min_m: f64, pool_m: f64, min_roads: usize)
                             -> PyResult<Vec<String>> {
    use std::collections::HashSet;
    #[derive(Default)]
    struct Class {
        total: f64,
        unpaved: f64,
        roads: HashSet<String>,
        unpaved_roads: HashSet<String>,
    }
    let mut stats = BTreeMap::<String, Class>::new();
    let mut seen = HashSet::new();
    let mut total_order = Vec::new();
    let mut unpaved_order = Vec::new();
    let mut pooled_roads = HashSet::new();
    for (ids, kinds, lens, unpaved, keys) in layers {
        let lens = lens.as_slice()?;
        for ((((id, kind), &length), unpaved), key) in ids.into_iter().zip(kinds).zip(lens).zip(unpaved).zip(keys) {
            if !seen.insert(id) { continue; }
            let stat = stats.entry(kind.clone()).or_insert_with(|| {
                total_order.push(kind.clone());
                Class::default()
            });
            stat.total += length;
            if unpaved {
                if stat.unpaved_roads.is_empty() { unpaved_order.push(kind); }
                stat.unpaved += length;
                stat.unpaved_roads.insert(key.clone());
                pooled_roads.insert(key.clone());
            }
            stat.roads.insert(key);
        }
    }
    let sum = py.import("builtins")?.getattr("sum")?;
    let total: f64 = sum.call1((total_order.iter().map(|c| stats[c].total).collect::<Vec<_>>(),))?.extract()?;
    let unpaved: f64 = sum.call1((unpaved_order.iter().map(|c| stats[c].unpaved).collect::<Vec<_>>(),))?.extract()?;
    let pooled = total >= pool_m && unpaved >= share * total && pooled_roads.len() >= min_roads;
    Ok(classes.into_iter().filter(|c| match stats.get(c) {
        Some(s) if s.total >= min_m && s.roads.len() >= min_roads => {
            !(s.unpaved < share * s.total) && (s.unpaved_roads.len() >= min_roads || pooled)
        }
        _ => pooled,
    }).collect())
}
