//! Local place-name selection. Keep source cells separate and only decode
//! a winning name in the selected language. The Python host owns storage,
//! downloads, cache lifetime and the country-to-language mapping.
mod core;
use crate::roadnet::pyfloat::py_round;
use core::{Area, Frame, Row, Town};
use numpy::{
    ndarray::{Array1, Array2, Array3},
    IntoPyArray, PyArray1, PyArray3, PyReadonlyArray1, PyReadonlyArray2, PyReadonlyArray3,
};
use pyo3::{
    exceptions::PyValueError,
    intern,
    prelude::*,
    types::{PyDict, PyFloat, PyList, PySet, PyString},
};
type Obj<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

fn get<'py>(d: &Dict<'py>, name: &str) -> PyResult<Obj<'py>> {
    Ok(d.get_item(name)?
        .unwrap_or_else(|| d.py().None().into_bound(d.py())))
}

fn numbers<'py>(
    asarray: &Obj<'py>,
    d: &Dict<'py>,
    key: &str,
) -> PyResult<PyReadonlyArray1<'py, f64>> {
    Ok(asarray
        .call1((d.as_any().get_item(key)?, d.py().get_type::<PyFloat>()))?
        .extract::<PyReadonlyArray1<f64>>()?)
}

fn string(col: &Obj<'_>, i: usize) -> PyResult<String> {
    if col.is_none() {
        return Ok(String::new());
    }
    Ok(col.get_item(i)?.str()?.extract::<String>()?)
}

fn name<'py>(table: &Dict<'py>, i: usize, lang: &str) -> PyResult<Bound<'py, PyString>> {
    if !lang.is_empty() {
        if let Some(names) = table.get_item(format!("name_{lang}"))? {
            let local = names.get_item(i)?.str()?;
            if local.is_truthy()? {
                return Ok(local);
            }
        }
    }
    table.as_any().get_item("name")?.get_item(i)?.str()
}

struct Cell<'py> {
    towns: Dict<'py>,
    areas: Dict<'py>,
    borders: Obj<'py>,
}

fn table<'py>(v: Obj<'py>) -> PyResult<Dict<'py>> {
    if !v.is_truthy()? {
        return Ok(PyDict::new(v.py()));
    }
    Ok(v.cast_into::<PyDict>()?)
}

fn earlier(cells: &[Cell<'_>], a: Row, b: Row) -> PyResult<bool> {
    Ok(string(&get(&cells[a.cell].towns, "id")?, a.index)?
        < string(&get(&cells[b.cell].towns, "id")?, b.index)?)
}

fn inconsistent() -> PyErr {
    PyValueError::new_err("inconsistent division columns")
}

// A town that is beyond the maximum reach may still be the closest
// town for resolving an overlap, but its class and population don't matter.
fn candidates(
    cells: &[Cell<'_>],
    frame: &Frame,
    asarray: &Obj<'_>,
) -> PyResult<(Vec<Town>, Option<Row>)> {
    let mut found = Vec::new();
    let mut near: Option<(f64, Row)> = None;
    for (cell, c) in cells.iter().enumerate() {
        let d = &c.towns;
        if !d.contains("lat")? {
            continue;
        }
        let lat = numbers(asarray, d, "lat")?;
        let lat = lat.as_array();
        if lat.is_empty() {
            continue;
        }
        let lon = numbers(asarray, d, "lon")?;
        let lon = lon.as_array();
        let pop = if d.contains("population")? {
            Some(numbers(asarray, d, "population")?)
        } else {
            None
        };
        let pop = pop.as_ref().map(|v| v.as_array());
        if lat.len() != lon.len() || pop.as_ref().is_some_and(|p| p.len() != lat.len()) {
            return Err(inconsistent());
        }
        let classes = get(d, "class")?;
        for i in 0..lat.len() {
            let (y, x) = (lat[i], lon[i]);
            let distance = frame.distance(y, x);
            let row = Row { cell, index: i };
            let closer = if let Some((old, prev)) = near {
                // NumPy's lexsort puts NaN distances last.
                if distance == old || (distance.is_nan() && old.is_nan()) {
                    earlier(cells, row, prev)?
                } else {
                    distance < old || old.is_nan()
                }
            } else {
                true
            };
            if closer {
                near = Some((distance, row));
            }
            if distance > core::REACH_MAX || distance.is_nan() {
                continue;
            }
            let rank = core::class(&string(&classes, i)?);
            let score = distance / core::reach(pop.as_ref().map_or(f64::NAN, |p| p[i]), rank);
            if score <= 1. {
                found.push(Town {
                    row,
                    lat: y,
                    lon: x,
                    district: rank == core::CLASS_POP.len(),
                    score,
                });
            }
        }
    }
    Ok((found, near.map(|(_, row)| row)))
}

fn crossings(
    cells: &[Cell<'_>],
    frame: &Frame,
    towns: &[Town],
    asarray: &Obj<'_>,
) -> PyResult<Vec<bool>> {
    if towns.is_empty() {
        return Ok(Vec::new());
    }
    let py = asarray.py();
    let mut mask = vec![false; towns.len()];
    let mut lines = Array2::<f64>::zeros((0, 2));
    let starts = |n: usize| Array1::from_iter((0..=n).map(|i| 2 * i as i64));
    let mut offsets = Array1::<i64>::zeros(0);
    for cell in cells {
        let b = &cell.borders;
        if b.is_none() || b.len()? == 0 {
            continue;
        }
        let b = asarray
            .call1((b, py.get_type::<PyFloat>()))?
            .extract::<PyReadonlyArray3<f64>>()?;
        let b = b.as_array();
        if b.shape()[1..] != [2, 2] {
            return Err(PyValueError::new_err("expected lon/lat border segments"));
        }
        if lines.is_empty() {
            lines = Array2::zeros((towns.len() * 2, 2));
            for (i, town) in towns.iter().enumerate() {
                let [x, y] = frame.xy(town.lat, town.lon);
                lines[[2 * i + 1, 0]] = x;
                lines[[2 * i + 1, 1]] = y;
            }
            offsets = starts(towns.len());
        }
        let n = b.shape()[0];
        let hits = py.detach(|| {
            let mut xy = Array2::<f64>::zeros((n * 2, 2));
            for i in 0..n * 2 {
                let [x, y] = frame.xy(b[[i / 2, i % 2, 1]], b[[i / 2, i % 2, 0]]);
                xy[[i, 0]] = x;
                xy[[i, 1]] = y;
            }
            crate::segment_crossings_core(lines.view(), offsets.view(), xy.view(), starts(n).view())
        });
        for (i, _, _, _, _) in hits {
            mask[i] = true;
        }
    }
    Ok(mask)
}

fn areas(cells: &[Cell<'_>], frame: &Frame, asarray: &Obj<'_>, boxes: bool) -> PyResult<Vec<Area>> {
    let mut result = Vec::new();
    for (cell, c) in cells.iter().enumerate() {
        let d = &c.areas;
        let kind = get(d, "subtype")?;
        if kind.is_none() || kind.len()? == 0 {
            continue;
        }
        let n = kind.len()?;
        let country = get(d, "country")?;
        let region = get(d, "region")?;
        let id = get(d, "division_id")?;
        let bounds = if boxes {
            let a = ["x0", "y0", "x1", "y1"]
                .map(|k| numbers(asarray, d, k))
                .into_iter()
                .collect::<PyResult<Vec<_>>>()?;
            if a.iter().any(|v| v.as_array().len() != n) {
                return Err(inconsistent());
            }
            Some(a)
        } else {
            None
        };
        for index in 0..n {
            let inside = bounds.as_ref().is_some_and(|a| {
                a[0].as_array()[index] <= frame.lon
                    && frame.lon <= a[2].as_array()[index]
                    && a[1].as_array()[index] <= frame.lat
                    && frame.lat <= a[3].as_array()[index]
            });
            result.push(Area {
                row: Row { cell, index },
                kind: string(&kind, index)?,
                country: string(&country, index)?,
                region: string(&region, index)?,
                id: string(&id, index)?,
                inside,
            });
        }
    }
    Ok(result)
}

#[pyclass(frozen, module = "earthfast")]
struct PlaceNames;
#[pymethods]
impl PlaceNames {
    #[classattr]
    const ZOOM: i32 = core::ZOOM;
    #[classattr]
    const M_PER_DEG: f64 = core::M_PER_DEG;
    #[classattr]
    const REACH_R_KM: f64 = core::REACH_R;
    #[classattr]
    const REACH_EXP: f64 = core::REACH_EXP;
    #[classattr]
    const REACH_K: f64 = core::REACH_K;
    #[classattr]
    const REACH_MIN_KM: f64 = core::REACH_MIN;
    #[classattr]
    const REACH_MAX_KM: f64 = core::REACH_MAX;
    #[classattr]
    const UNCLASSED_POP: f64 = core::UNCLASSED_POP;
    #[classattr]
    const BORDER_MARGIN_DEG: f64 = core::BORDER_MARGIN;
    #[classattr]
    const LABELS_RADIUS_MAX_M: f64 = core::LABELS_RADIUS;

    #[staticmethod]
    fn class_pop(py: Python<'_>) -> PyResult<Dict<'_>> {
        let d = PyDict::new(py);
        for &(key, pop) in &core::CLASS_POP {
            d.set_item(key, pop)?;
        }
        Ok(d)
    }

    #[staticmethod]
    fn zoom_at(lat: f64, max_lat: f64) -> i32 {
        core::zoom(lat.min(max_lat).max(-max_lat))
    }

    #[staticmethod]
    fn box_for(lat: f64, lon: f64, search: f64, max_lat: f64) -> (f64, f64, f64, f64, i32) {
        let lat = lat.min(max_lat).max(-max_lat);
        let (s, w, n, e) = core::bounds(lat, lon, search);
        (s, w, n, e, core::zoom(lat))
    }

    #[staticmethod]
    fn distances<'py>(
        py: Python<'py>,
        lat: f64,
        lon: f64,
        ys: PyReadonlyArray1<'py, f64>,
        xs: PyReadonlyArray1<'py, f64>,
    ) -> PyResult<Bound<'py, PyArray1<f64>>> {
        let frame = Frame::new(lat, lon);
        let (ys, xs) = (ys.as_array(), xs.as_array());
        if ys.len() != xs.len() {
            return Err(inconsistent());
        }
        let values = py.detach(|| {
            ys.iter()
                .zip(xs.iter())
                .map(|(&y, &x)| frame.distance(y, x))
                .collect::<Vec<_>>()
        });
        Ok(values.into_pyarray(py))
    }

    #[staticmethod]
    fn reach<'py>(
        py: Python<'py>,
        population: PyReadonlyArray1<'py, f64>,
        classes: &Obj<'py>,
    ) -> PyResult<Bound<'py, PyArray1<f64>>> {
        let pop = population.as_array();
        let n = classes.len()?;
        if n != pop.len() && n != 1 && pop.len() != 1 {
            return Err(inconsistent());
        }
        let mut result = Vec::new();
        if n != 0 && !pop.is_empty() {
            for i in 0..n.max(pop.len()) {
                let rank = core::class(&string(classes, i % n)?);
                result.push(core::reach(pop[i % pop.len()], rank));
            }
        }
        Ok(result.into_pyarray(py))
    }

    #[staticmethod]
    fn pick<'py>(input: &Obj<'py>, lat: f64, lon: f64, language: &Obj<'py>) -> PyResult<Dict<'py>> {
        let py = input.py();
        let asarray = py.import("numpy")?.getattr("asarray")?;
        let mut cells = Vec::new();
        for v in input.try_iter()? {
            let v = v?;
            cells.push(Cell {
                towns: table(v.get_item(0)?)?,
                areas: table(v.get_item(1)?)?,
                borders: v.get_item(2)?,
            });
        }
        let frame = Frame::new(lat, lon);
        let (towns, near) = candidates(&cells, &frame, &asarray)?;
        let across = crossings(&cells, &frame, &towns, &asarray)?;
        let best = core::choose(&towns, &across, |a, b| earlier(&cells, a, b))?;
        let areas = areas(&cells, &frame, &asarray, best.is_none() && near.is_some())?;
        let (cc, rc) = if let Some(row) = best.or(near) {
            let table = &cells[row.cell].towns;
            (
                string(&get(table, "country")?, row.index)?,
                string(&get(table, "region")?, row.index)?,
            )
        } else {
            (String::new(), String::new())
        };
        let (country, region, unique_country) = if best.is_none() && near.is_some() {
            core::codes(&areas, &cc, &rc)
        } else {
            (cc.as_str(), rc.as_str(), false)
        };
        // A unique containing box gives the language callback the NumPy
        // string from the area column. A town or hint supplies a Python str.
        let lang = if unique_country {
            language.call1((py.import("numpy")?.getattr("str_")?.call1((country,))?,))?
        } else {
            language.call1((country,))?
        };
        let lang = lang.extract::<&str>()?;
        let (state, nation) = core::divisions(&areas, country, region);
        let result = PyDict::new(py);
        for (key, item) in [("place", best), ("region", state), ("country", nation)] {
            if let Some(row) = item {
                let cell = &cells[row.cell];
                result.set_item(
                    key,
                    name(
                        if key == "place" {
                            &cell.towns
                        } else {
                            &cell.areas
                        },
                        row.index,
                        lang,
                    )?,
                )?;
            } else {
                result.set_item(key, "")?;
            }
        }
        Ok(result)
    }

    #[staticmethod]
    fn label_radius(radius: f64) -> f64 {
        radius.clamp(1000., core::LABELS_RADIUS).max(1000.)
    }

    #[staticmethod]
    fn labels<'py>(
        input: &Obj<'py>,
        lat: f64,
        lon: f64,
        radius: f64,
        limit: isize,
        language: &Obj<'py>,
    ) -> PyResult<List<'py>> {
        let py = input.py();
        let asarray = py.import("numpy")?.getattr("asarray")?;
        let frame = Frame::new(lat, lon);
        let found = PyList::empty(py);
        for table in input.try_iter()? {
            let d = table?.cast_into::<PyDict>()?;
            let ys = numbers(&asarray, &d, "lat")?;
            let ys = ys.as_array();
            if ys.is_empty() {
                continue;
            }
            let xs = numbers(&asarray, &d, "lon")?;
            let xs = xs.as_array();
            if ys.len() != xs.len() {
                return Err(inconsistent());
            }
            let class = get(&d, "class")?;
            let kind = get(&d, "subtype")?;
            let country = get(&d, "country")?;
            let pop = get(&d, "population")?;
            for i in 0..ys.len() {
                let (y, x) = (ys[i], xs[i]);
                let dist = frame.distance(y, x) * 1000.;
                if dist > radius || dist.is_nan() {
                    continue;
                }
                let cls = string(&class, i)?;
                if !matches!(string(&kind, i)?.as_str(), "locality" | "localadmin") {
                    continue;
                }
                let lang = language.call1((string(&country, i)?,))?;
                let value = name(&d, i, lang.extract::<&str>()?)?;
                if value.is_truthy()? {
                    let pop = py
                        .get_type::<PyFloat>()
                        .call1((pop.get_item(i)?,))?
                        .extract::<f64>()?;
                    let rank = core::class(&cls);
                    found.append(((rank, -pop, &value), found.len(), (&value, y, x, cls, pop)))?;
                }
            }
        }
        // Keep CPython's stable ordering of unknown (NaN) populations.
        // The index prevents tied keys from comparing the payload.
        found.sort()?;
        let seen = PySet::empty(py)?;
        let out = PyList::empty(py);
        for item in found.iter() {
            if limit >= 0 && out.len() >= limit as usize {
                break;
            }
            let row = item.get_item(2)?;
            let key = (
                row.get_item(0)?,
                py_round(row.get_item(1)?.extract()?, 3),
                py_round(row.get_item(2)?.extract()?, 3),
            );
            if !seen.contains(&key)? {
                seen.add(key)?;
                out.append(row)?;
            }
        }
        if limit < 0 {
            return Ok(out.get_slice(0, out.len().saturating_sub(limit.unsigned_abs())));
        }
        Ok(out)
    }

    #[staticmethod]
    fn segments<'py>(features: &Obj<'py>, key: &Obj<'py>) -> PyResult<Bound<'py, PyArray3<f64>>> {
        let py = features.py();
        let mut segs = Vec::new();
        if !features.is_none() && features.len()? > 0 {
            let bounds = key
                .call_method0("bounds")?
                .extract::<(f64, f64, f64, f64)>()?;
            let asarray = py.import("numpy")?.getattr("asarray")?;
            for i in 0..features.len()? {
                for part in features
                    .call_method1(intern!(py, "parts"), (i,))?
                    .try_iter()?
                {
                    for ring in part?.try_iter()? {
                        let raw = asarray.call1((ring?, py.get_type::<PyFloat>()))?;
                        if raw.len()? < 2 {
                            continue;
                        }
                        let arr = raw.extract::<PyReadonlyArray2<f64>>()?;
                        let a = arr.as_array();
                        if a.ncols() != 2 {
                            return Err(inconsistent());
                        }
                        for j in 1..a.nrows() {
                            let (u, v) = ([a[[j - 1, 0]], a[[j - 1, 1]]], [a[[j, 0]], a[[j, 1]]]);
                            if core::nearby(bounds, u, v) {
                                segs.extend(u);
                                segs.extend(v);
                            }
                        }
                    }
                }
            }
        }
        let array =
            Array3::from_shape_vec((segs.len() / 4, 2, 2), segs).map_err(|_| inconsistent())?;
        Ok(array.into_pyarray(py))
    }
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("PLACE_NAMES_ABI", 1)?;
    m.add_class::<PlaceNames>()
}
