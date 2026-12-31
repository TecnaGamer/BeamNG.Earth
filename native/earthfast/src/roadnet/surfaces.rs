//! Road surfaces from the map's values (roads.surface_token, roads.surface_kind, roads._map_surface_values and
//! _spec_inputs' surface columns), byte for byte the Python they replaced.

use std::{borrow::Cow, collections::{BTreeMap, BTreeSet}};

use numpy::{IntoPyArray, PyArray1};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};

use super::pyobj::{items, py_str, py_strip};
use super::pyobj::CArr1;
use super::regional::{self, tagged_share, Limits};
use super::words::{self, missing, photo_surface, token, Host, Kind, List, Table, Tokens};

/// This Python's own str.lower() and sum().
struct Python<'py>(pyo3::Python<'py>);

impl Host for Python<'_> {
    type Error = PyErr;

    /// ASCII by itself, anything else by CPython's own (its Unicode tables and special casing: the token is an output,
    /// Spec.surf).
    fn lower<'a>(&self, s: &'a str) -> PyResult<Cow<'a, str>> {
        if s.is_ascii() {
            return Ok(if s.bytes().any(|b| b.is_ascii_uppercase()) { s.to_ascii_lowercase().into() } else { s.into() });
        }
        Ok(PyString::new(self.0, s).call_method0("lower")?.extract::<String>()?.into())
    }

    fn sum(&self, terms: &[f64]) -> PyResult<f64> {
        self.0.import("builtins")?.getattr("sum")?.call1((terms.to_vec(),))?.extract()
    }
}

/// The names of the kinds by their codes (roads._KINDS).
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

impl Table for SurfaceRules {
    fn list(&self, token: &str) -> Option<List> {
        let sets = [(&self.paved, List::Paved), (&self.cobble, List::Cobble), (&self.gravel, List::Gravel),
                    (&self.unpaved, List::Unpaved)];
        sets.into_iter().find(|(set, _)| set.contains(token)).map(|(_, list)| list)
    }

    fn paved(&self, class: Option<&str>) -> bool {
        class.and_then(|c| self.style_paved.get(c).copied()).unwrap_or(self.unknown_paved)
    }
}

fn opt_str(v: &Bound<'_, PyAny>) -> PyResult<Option<String>> {
    if v.is_none() { Ok(None) } else { Ok(Some(py_str(v)?)) }
}

#[pymethods]
impl SurfaceRules {
    /// Pick the longest surface outside the joined way, in map order.
    fn merged_surface<'py>(&self, py: pyo3::Python<'py>, cls: &str, osm: &Bound<'py, PyAny>, own: Vec<(f64, f64)>,
                           rules: Vec<(Bound<'py, PyAny>, f64, f64)>, rock: BTreeSet<String>, grass: BTreeSet<String>)
                           -> PyResult<Bound<'py, PyAny>> {
        let (looks, rules) = (Looks { py: Python(py), rules: self, rock, grass }, texts(rules)?);
        Ok(match words::replacement(&looks, cls, &py_str(osm)?, &own, borrowed(&rules))? {
            Some(v) => PyString::new(py, v).into_any(),
            None => osm.clone(),
        })
    }

    #[pyo3(signature = (col, records, classes, ways, surfaces, rock, grass))]
    fn osm_surface_column<'py>(&self, py: pyo3::Python<'py>, col: Bound<'py, PyAny>, records: Bound<'py, PyAny>,
                               classes: Option<&Bound<'py, PyAny>>, ways: Bound<'py, PyAny>, surfaces: Bound<'py, PyAny>,
                               rock: BTreeSet<String>, grass: BTreeSet<String>) -> PyResult<Bound<'py, PyAny>> {
        if col.is_none() || records.is_none() || ways.is_none() || ways.getattr("feature")?.len()? == 0
            || surfaces.is_none() || surfaces.getattr("feature")?.len()? == 0 {
            return Ok(col);
        }
        let looks = Looks { py: Python(py), rules: self, rock, grass };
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
            if missing(osm) { continue; }
            let record = py_str(&records.get_item(i)?)?;
            let ways: Vec<(Bound<'_, PyAny>, f64, f64)> = ways.call_method1("for_feature", (i,))?.extract()?;
            let mut own = Vec::new();
            for (way, a, b) in ways {
                if py_str(&way)? == record { own.push((a, b)); }
            }
            let rules = surfaces.call_method1("for_feature", (i,))?.extract::<Vec<_>>()?;
            if own.is_empty() || rules.is_empty() { continue; }
            let cls = match classes { Some(c) => py_str(&c.get_item(i)?)?, None => "unknown".to_owned() };
            let rules = texts(rules)?;
            if let Some(v) = words::replacement(&looks, &cls, osm, &own, borrowed(&rules))? {
                if values.is_none() {
                    values = Some(col.call_method0("tolist")?.try_iter()?.map(|x| py_str(&x?)).collect::<PyResult<_>>()?);
                }
                let index = if i < 0 { n + i } else { i } as usize; // col[i] already checked the bounds
                values.as_mut().unwrap()[index] = v.to_owned();
            }
        }
        match values {
            None => Ok(col),
            Some(v) => crate::textcol::text_column(py, PyList::new(py, v)?.into_any()),
        }
    }

    /// Select surfaced minor roads in feature order. Lengths are fetched only for these indices.
    #[pyo3(signature = (ids, classes, names, values, regional))]
    fn regional_rows<'py>(&self, py: pyo3::Python<'py>, ids: &Bound<'py, PyAny>,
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
                keys.push(regional::vote_name(&name).map_or_else(|| format!("i:{fid}"), |name| format!("n:{name}")));
                let value = py_str(&value)?;
                unpaved.push(self.kind_of(Some(&c), Some(&token(&Python(py), &value)?)).unpaved());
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
    fn token(&self, py: pyo3::Python<'_>, surface: &Bound<'_, PyAny>) -> PyResult<Option<String>> {
        match opt_str(surface)? {
            None => Ok(None),
            Some(s) => Ok(Some(token(&Python(py), &s)?.into_owned())),
        }
    }

    /// roads.surface_kind(cls, surface): "paved", "cobble", "gravel" or "dirt" (cls: STYLE's class, another or None
    /// as "unknown").
    fn kind(&self, py: pyo3::Python<'_>, cls: &Bound<'_, PyAny>, surface: &Bound<'_, PyAny>) -> PyResult<&'static str> {
        let s = opt_str(surface)?;
        let t = s.as_deref().map(|s| token(&Python(py), s)).transpose()?;
        if let Ok(c) = cls.cast_exact::<PyString>() {
            return Ok(KINDS[self.kind_of(Some(c.to_str()?), t.as_deref()) as usize]);
        }
        // (any other class value as the Python asked it, at its own points: `cls != "track"` its rich comparison,
        // STYLE.get(cls) a dict's lookup, its hash and ==; a str subclass's __str__ is never asked: Codex round 2 on
        // ec3397ee)
        let paved = || {
            let style = PyDict::new(py);
            for (k, v) in &self.style_paved {
                style.set_item(k, *v)?;
            }
            style.get_item(cls)?.map_or(Ok(self.unknown_paved), |v| v.is_truthy())
        };
        let list = t.as_deref().and_then(|t| self.list(t));
        Ok(KINDS[words::kind(t.as_deref(), list, || Ok(!cls.ne("track")?), paved)? as usize])
    }

    /// _spec_inputs' surface columns: {"skind" int8 (surface_kind of each class and value), "stok" int32 (its token's
    /// index in "tokens", -1 for no value), "reg_pre" bool (the regional gravel rule may decide it: REGIONAL_ON, no
    /// value, a REGIONAL_CLASSES class, no mapped lanes, no good smoothness, no paved photo verdict), "tokens" (in
    /// order of first appearance)}. vals: each feature's value (None: none); verdicts: the aerial's [(feature,
    /// verdict)] (roadsurf.layer_verdicts) on the roads with no value: unpaved -> "gravel" (a track stays as it is),
    /// another -> a paved photo verdict ("asphalt" for a track).
    #[pyo3(signature = (cls, vals, verdicts, unpaved, osm_lanes, good, regional_on, regional))]
    #[allow(clippy::too_many_arguments)]
    fn spec_surfaces<'py>(&self, py: pyo3::Python<'py>, cls: Vec<String>, vals: Bound<'py, PyList>,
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
            photo[i] |= v != unpaved;
            vals[i] = photo_surface(v == unpaved, &cls[i]).map(str::to_owned);
        }
        let regional: BTreeSet<String> = regional.into_iter().collect();
        let mut tokens = Tokens::default();
        let (mut skind, mut stok) = (Vec::with_capacity(n), Vec::with_capacity(n));
        for (cls, v) in cls.iter().zip(&vals) {
            let t = v.as_deref().map(|s| token(&Python(py), s)).transpose()?;
            skind.push(self.kind_of(Some(cls), t.as_deref()) as i8);
            stok.push(t.map_or(-1, |t| tokens.index(t)));
        }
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
    fn sweden_surfaces<'py>(&self, py: pyo3::Python<'py>, cls: Vec<String>, sweden: CArr1<'py, bool>,
                            osm_surface: Option<Bound<'py, PyAny>>, tokens: Vec<String>)
                            -> PyResult<(Bound<'py, PyArray1<bool>>, Bound<'py, PyArray1<i8>>,
                                         Bound<'py, PyArray1<i32>>, Bound<'py, PyList>)> {
        let se = sweden.as_slice()?;
        let n = se.len();
        let mut tok = Tokens::default();
        for t in &tokens {
            tok.index(t.into());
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
            if !words::tagged(&tag) {
                continue;
            }
            let t = token(&Python(py), &tag)?;
            se_tag[j] = true;
            se_kind[j] = self.kind_of(cls.get(j).map(|c| c.as_str()), Some(&t)) as i8;
            se_tok[j] = tok.index(t.into_owned().into());
        }
        Ok((se_tag.into_pyarray(py), se_kind.into_pyarray(py), se_tok.into_pyarray(py), PyList::new(py, tok.list)?))
    }
}

/// roads._map_surface_values: each feature's surface value: OpenStreetMap's surface (str(), stripped; not "", "nan"
/// or "none" in any case), else the surface rule's value covering the most of it (the table's own element, a numpy
/// str), else None.
#[pyfunction]
#[pyo3(signature = (n, osm_surface, table))]
pub fn map_surface_values<'py>(py: pyo3::Python<'py>, n: usize, osm_surface: Option<Bound<'py, PyAny>>,
                               table: Option<Bound<'py, PyAny>>) -> PyResult<Bound<'py, PyList>> {
    let mut out: Vec<Option<Bound<'py, PyAny>>> = vec![None; n];
    if let Some(vals) = items(osm_surface.as_ref())? {
        for (i, v) in vals.iter().enumerate().take(n) {
            let s = py_str(v)?;
            let s = py_strip(&s);
            if !missing(s) {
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
pub fn aisles<'py>(py: pyo3::Python<'py>, sweden: CArr1<'py, bool>, table: Option<Bound<'py, PyAny>>)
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

/// The surfaces along a road as text.
fn texts(rules: Vec<(Bound<'_, PyAny>, f64, f64)>) -> PyResult<Vec<(String, f64, f64)>> {
    rules.into_iter().map(|(value, a, b)| Ok((py_str(&value)?, a, b))).collect()
}

fn borrowed(rules: &[(String, f64, f64)]) -> impl Iterator<Item = (&str, f64, f64)> {
    rules.iter().map(|(value, a, b)| (value.as_str(), *a, *b))
}

struct Looks<'a, 'py> {
    py: Python<'py>,
    rules: &'a SurfaceRules,
    rock: BTreeSet<String>,
    grass: BTreeSet<String>,
}

impl Host for Looks<'_, '_> {
    type Error = PyErr;
    fn lower<'a>(&self, s: &'a str) -> PyResult<Cow<'a, str>> {
        self.py.lower(s)
    }
    fn sum(&self, terms: &[f64]) -> PyResult<f64> {
        self.py.sum(terms)
    }
}

impl Table for Looks<'_, '_> {
    fn list(&self, token: &str) -> Option<List> {
        self.rules.list(token)
    }
    fn paved(&self, class: Option<&str>) -> bool {
        self.rules.paved(class)
    }
}

impl words::Ground for Looks<'_, '_> {
    fn rockish(&self, token: &str) -> bool {
        self.rock.contains(token)
    }
    fn grassy(&self, token: &str) -> bool {
        self.grass.contains(token)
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

/// roads._regional_unpaved_made's vote: the classes (of `classes`) whose roads without a surface are unpaved. layers:
/// (ids, classes, lengths m, unpaved, names or ids) of a cell and those round it. Summed by Python's built-in sum, with
/// its version-specific float accumulation.
#[pyfunction]
pub fn regional_unpaved<'py>(py: pyo3::Python<'py>, layers: Vec<(Vec<String>, Vec<String>, CArr1<'py, f64>, Vec<bool>, Vec<String>)>,
                             classes: Vec<String>, share: f64, min_m: f64, pool_m: f64, min_roads: usize)
                             -> PyResult<Vec<String>> {
    // (a class that nobody asks about counts in the pool, too)
    let mut codes = BTreeMap::new();
    for kind in classes.iter().chain(layers.iter().flat_map(|l| &l.1)) {
        let next = codes.len();
        codes.entry(kind.as_str()).or_insert(next);
    }
    let mut rows = Vec::new();
    for (ids, kinds, lens, unpaved, keys) in &layers {
        for ((((id, kind), &length), &unpaved), key) in ids.iter().zip(kinds).zip(lens.as_slice()?).zip(unpaved).zip(keys) {
            rows.push((id.as_str(), codes[kind.as_str()], length, unpaved, key.as_str()));
        }
    }
    let limits = Limits { share, min_m, pool_m, min_roads };
    let got = regional::vote(rows.into_iter(), codes.len(), &limits, |terms| Python(py).sum(terms))?;
    Ok(classes.iter().filter(|c| got[codes[c.as_str()]]).cloned().collect())
}
