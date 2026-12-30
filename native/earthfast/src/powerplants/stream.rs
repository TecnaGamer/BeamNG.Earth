//! Plan one plant tile before the ground query. The plan owns only plain
//! values. Elevation and frame projection run between the two native calls.
use super::{pp_layout, pp_seed, pp_structure, Kit};
use numpy::{IntoPyArray, PyArray1, PyReadonlyArray1};
use pyo3::{exceptions::PyValueError, prelude::*, IntoPyObjectExt};

#[pyfunction]
fn pp_kit_eligible(area: bool, fuel: &str, mw: f64) -> bool {
    // Only coal and nuclear have current sources for retirement dates.
    !area
        && match fuel {
            "C" => mw >= 100.,
            "N" => mw >= 0.,
            _ => false,
        }
}

fn oriented(id: &str, fuel: &str, mw: f64, closed: bool, gone: bool) -> Kit {
    let (mut solids, mut sources, mut lights, _, yaw) =
        pp_layout(pp_seed(id), fuel, mw, closed, gone);
    let angle = yaw.to_radians();
    let (c, s) = (libm::cos(angle), libm::sin(angle));
    let rotate = |x: &mut f64, y: &mut f64| (*x, *y) = (*x * c - *y * s, *x * s + *y * c);
    for (_, x, y, _, bearing, _, _, _) in &mut solids {
        rotate(x, y);
        *bearing = (*bearing + yaw).rem_euclid(360.);
    }
    for (_, x, y, _, _) in &mut sources {
        rotate(x, y);
    }
    for (x, y, _) in &mut lights {
        rotate(x, y);
    }
    Kit {
        solids,
        sources,
        lights,
    }
}

#[pyfunction]
fn pp_kit(
    py: Python<'_>,
    id: &str,
    fuel: &str,
    mw: f64,
    closed: bool,
    gone: bool,
) -> PyResult<Py<PyAny>> {
    let k = oriented(id, fuel, mw, closed, gone);
    (k.solids, k.sources, k.lights).into_py_any(py)
}

struct Mouth {
    kind: &'static str,
    height: f64,
    radius: f64,
    base: Option<f64>,
}

fn plume(kind: i64, diameter: Option<f64>, height: Option<f64>, fuel: &str) -> Option<Mouth> {
    let h = height.filter(|v| *v != 0.);
    let cells = || Mouth {
        kind: "cells",
        height: h.unwrap_or(18.) + 0.5,
        radius: (diameter.filter(|v| *v != 0.).unwrap_or(28.) / 2.).clamp(6., 40.),
        base: None,
    };
    let dims = match kind {
        2 => return Some(cells()),
        0 => match pp_structure(0, diameter.unwrap_or(90.), 1., h.unwrap_or(f64::NAN)) {
            Some(v) => v,
            None => return Some(cells()),
        },
        _ if fuel == "N" => return None,
        _ => {
            let d = diameter.unwrap_or_else(|| height.map_or(8., |v| (v / 16.).max(2.)));
            pp_structure(1, d.clamp(1.5, 40.), 1., h.unwrap_or(f64::NAN))?
        }
    };
    let (_, height, base, _, _, radius) = dims;
    Some(Mouth {
        kind: if kind == 0 { "tower" } else { "stack" },
        height: height + 1.,
        radius,
        base: Some(base),
    })
}

#[pyfunction]
fn pp_plume(
    py: Python<'_>,
    kind: i64,
    diameter: Option<f64>,
    height: Option<f64>,
    fuel: &str,
) -> PyResult<Py<PyAny>> {
    match plume(kind, diameter, height, fuel) {
        None => Ok(py.None()),
        Some(m) => match m.base {
            Some(base) => (m.kind, m.height, m.radius, base).into_py_any(py),
            None => (m.kind, m.height, m.radius).into_py_any(py),
        },
    }
}

#[derive(FromPyObject)]
#[pyo3(from_item_all, rename_all = "camelCase")]
struct Plant {
    id: String,
    name: String,
    fuel: String,
    mw: Option<i64>,
    closed: bool,
    lat: f64,
    lon: f64,
    osm_area: bool,
    towers_gone: bool,
}
#[derive(FromPyObject)]
#[pyo3(from_item_all)]
struct Structure {
    kind: i64,
    osm: String,
    lat: f64,
    lon: f64,
    diam: Option<f64>,
    height: Option<f64>,
}

struct Site {
    plant: Plant,
    mapped: Vec<Structure>,
    kit: Option<Kit>,
}
#[pyclass(frozen)]
struct PlantTile {
    sites: Vec<Site>,
    points: usize,
}

#[pyfunction]
fn pp_stream_plan(
    py: Python<'_>,
    plants: Vec<(usize, Plant, Vec<Structure>)>,
) -> (
    PlantTile,
    Bound<'_, PyArray1<f64>>,
    Bound<'_, PyArray1<f64>>,
) {
    let (tile, lat, lon) = plan(plants);
    (tile, lat.into_pyarray(py), lon.into_pyarray(py))
}

fn plan(plants: Vec<(usize, Plant, Vec<Structure>)>) -> (PlantTile, Vec<f64>, Vec<f64>) {
    let mut sites = Vec::with_capacity(plants.len());
    let points = plants.iter().map(|(_, _, m)| 1 + m.len()).sum();
    let (mut lat, mut lon) = (Vec::with_capacity(points), Vec::with_capacity(points));
    for (_, p, mapped) in plants {
        lat.push(p.lat);
        lon.push(p.lon);
        let mw = p.mw.unwrap_or(0) as f64;
        let kit = (mapped.is_empty() && pp_kit_eligible(p.osm_area, &p.fuel, mw))
            .then(|| oriented(&p.id, &p.fuel, mw, p.closed, p.towers_gone));
        for s in &mapped {
            lat.push(s.lat);
            lon.push(s.lon);
        }
        sites.push(Site {
            plant: p,
            mapped,
            kit,
        });
    }
    (PlantTile { sites, points }, lat, lon)
}

// Preserve the order of the published JSON, including h/r versus r/h.
#[derive(IntoPyObject)]
struct Row<'a> {
    id: &'a str,
    name: &'a str,
    fuel: &'a str,
    mw: Option<i64>,
    closed: bool,
    x: f64,
    y: f64,
    z: f64,
    sources: Vec<Source<'a>>,
    solids: Vec<Solid<'a>>,
    lights: Vec<[f64; 3]>,
    stands: Vec<Stand>,
}
#[derive(IntoPyObject)]
struct Source<'a> {
    id: String,
    kind: &'a str,
    x: f64,
    y: f64,
    z: f64,
    r: f64,
    h: f64,
}
#[derive(IntoPyObject)]
struct Stand {
    id: String,
    kind: &'static str,
    x: f64,
    y: f64,
    z: f64,
    h: f64,
    r: f64,
}
#[derive(IntoPyObject)]
struct Solid<'a> {
    shape: &'a str,
    x: f64,
    y: f64,
    z: f64,
    yaw: f64,
    sx: f64,
    sy: f64,
    sz: f64,
}

// Round the original binary64 to decimal places like Python. If scaling
// loses the low bits at a half, recover their sign before breaking ties.
fn rounded(v: f64, scale: f64) -> f64 {
    if !v.is_finite() {
        return v;
    }
    if v.abs() >= 2_f64.powi(52) / scale {
        // Beyond the range of exact scaled integers, use decimal formatting.
        let digits = if scale == 100. { 2 } else { 4 };
        return format!("{v:.digits$}").parse().expect("finite decimal");
    }
    let product = v * scale;
    let n = if product.fract().abs() == 0.5 {
        let residual = libm::fma(v, scale, -product);
        if residual < 0. {
            product.floor()
        } else if residual > 0. {
            product.ceil()
        } else {
            product.round_ties_even()
        }
    } else {
        product.round()
    };
    n / scale
}
fn cm(v: f64) -> f64 {
    rounded(v, 100.)
}

impl Site {
    fn row(&self, xyz: &impl Fn(usize) -> (f64, f64, f64), first: usize) -> Row<'_> {
        let p = &self.plant;
        let (px, py, pz) = xyz(first);
        let mut row = Row {
            id: &p.id,
            name: &p.name,
            fuel: &p.fuel,
            mw: p.mw,
            closed: p.closed,
            x: cm(px),
            y: cm(py),
            z: cm(pz),
            sources: vec![],
            solids: vec![],
            lights: vec![],
            stands: vec![],
        };
        for (i, s) in self.mapped.iter().enumerate() {
            if p.towers_gone && s.kind != 1 {
                continue;
            }
            let Some(m) = plume(s.kind, s.diam, s.height, &p.fuel) else {
                continue;
            };
            let (x, y, z) = xyz(first + 1 + i);
            let id = format!("osm:{}", s.osm);
            if !p.closed {
                row.sources.push(Source {
                    id: id.clone(),
                    kind: m.kind,
                    x: cm(x),
                    y: cm(y),
                    z: cm(z + m.height),
                    r: cm(m.radius),
                    h: cm(m.height),
                });
            }
            // A closed plant still has its mapped structures.
            if let Some(base) = m.base {
                row.stands.push(Stand {
                    id,
                    kind: m.kind,
                    x: cm(x),
                    y: cm(y),
                    z: cm(z),
                    h: cm(m.height - 1.),
                    r: cm(base),
                });
            }
        }
        if let Some(k) = &self.kit {
            for (shape, x, y, z, yaw, a, b, c) in &k.solids {
                row.solids.push(Solid {
                    shape,
                    x: cm(px + x),
                    y: cm(py + y),
                    z: cm(pz + z),
                    yaw: cm(*yaw),
                    sx: rounded(*a, 1e4),
                    sy: rounded(*b, 1e4),
                    sz: rounded(*c, 1e4),
                });
            }
            for (i, (kind, x, y, z, r)) in k.sources.iter().enumerate() {
                row.sources.push(Source {
                    id: format!("{}:k{i}", p.id),
                    kind,
                    x: cm(px + x),
                    y: cm(py + y),
                    z: cm(pz + z),
                    r: cm(*r),
                    h: cm(*z),
                });
            }
            row.lights = k
                .lights
                .iter()
                .map(|(x, y, z)| [cm(px + x), cm(py + y), cm(pz + z)])
                .collect();
        }
        row
    }
}

#[pymethods]
impl PlantTile {
    fn rows<'py>(
        &self,
        py: Python<'py>,
        x: PyReadonlyArray1<'_, f64>,
        y: PyReadonlyArray1<'_, f64>,
        z: PyReadonlyArray1<'_, f64>,
    ) -> PyResult<Bound<'py, pyo3::types::PyList>> {
        let (x, y, z) = (x.as_array(), y.as_array(), z.as_array());
        if [x.len(), y.len(), z.len()] != [self.points; 3] {
            return Err(PyValueError::new_err(
                "one projected position per plant and structure",
            ));
        }
        let xyz = |j: usize| (x[j], y[j], z[j]);
        let mut first = 0;
        // Convert and release each site before assembling the next one.
        let rows = pyo3::types::PyList::empty(py);
        for site in &self.sites {
            rows.append(site.row(&xyz, first))?;
            first += 1 + site.mapped.len();
        }
        Ok(rows)
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("PLANT_STREAM_ABI", 1)?;
    m.add_function(wrap_pyfunction!(pp_kit_eligible, m)?)?;
    m.add_function(wrap_pyfunction!(pp_kit, m)?)?;
    m.add_function(wrap_pyfunction!(pp_plume, m)?)?;
    m.add_function(wrap_pyfunction!(pp_stream_plan, m)?)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn exact_decimal_half_and_lost_bits() {
        assert_eq!(cm(2.675), 2.67);
        assert_eq!(cm(-2.675), -2.67);
        assert_eq!(cm(-0.125), -0.12);
        assert_eq!(cm(0.375), 0.38);
        assert_eq!(rounded(0.03125, 1e4), 0.0312);
        assert_eq!(cm(-0.001).to_bits(), (-0.0f64).to_bits());
    }
    #[test]
    fn mapped_sources_and_vent_exclusions() {
        assert!(plume(1, None, None, "N").is_none());
        assert!(plume(1, Some(6.), Some(5.), "G").is_none());
        let tower = plume(0, None, None, "N").unwrap();
        assert_eq!((tower.kind, tower.base), ("tower", Some(45.)));
        let bank = plume(0, Some(5.), None, "C").unwrap();
        assert_eq!(
            (bank.kind, bank.radius, bank.height, bank.base),
            ("cells", 6., 18.5, None)
        );
    }
    #[test]
    fn eligible_fuels_and_thresholds() {
        assert!(!pp_kit_eligible(false, "C", 99.));
        assert!(pp_kit_eligible(false, "C", 100.));
        assert!(pp_kit_eligible(false, "N", 0.));
        assert!(!pp_kit_eligible(true, "N", 1000.));
        assert!(!pp_kit_eligible(false, "G", 1000.));
    }
}
