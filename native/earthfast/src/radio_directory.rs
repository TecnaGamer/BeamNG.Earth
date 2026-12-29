//! Adapter for radio.py. Keep CPython's JSON decoder and the original
//! Request host check. No resolver, network client or audio thread here.
mod core;
use ::radio::propagation::Position;
use core::{Point, Request, Selection, Tile};
use pyo3::{
    exceptions::{PyValueError, PyZeroDivisionError},
    intern,
    prelude::*,
    types::{PyDict, PyFloat, PyInt, PyList, PyTuple},
};
use std::path::PathBuf;

type Obj<'py> = Bound<'py, PyAny>;
fn exact_number(value: &Obj<'_>) -> bool {
    value.is_exact_instance_of::<PyFloat>() || value.is_exact_instance_of::<PyInt>()
}
fn position((lat, lon): Point) -> Option<Position> {
    Position::new(lat, lon)
}

#[pyclass(frozen, module = "earthfast")]
struct RadioDirectory {
    base: String,
    query: String,
}

#[pymethods]
impl RadioDirectory {
    #[new]
    fn new(base: String, query: String) -> Self {
        Self { base, query }
    }
    fn snap<'py>(&self, lat: f64, lon: f64, step: &Obj<'py>) -> PyResult<Bound<'py, PyTuple>> {
        let scale = step.extract::<f64>()?;
        if scale == 0. {
            return Err(PyZeroDivisionError::new_err("float division by zero"));
        }
        let result = core::snap((lat, lon), scale);
        if step.is_instance_of::<PyInt>() {
            (result.0 as i64, result.1 as i64).into_pyobject(step.py())
        } else {
            result.into_pyobject(step.py())
        }
    }
    fn point(&self, lat: &Obj<'_>, lon: &Obj<'_>) -> PyResult<bool> {
        Ok(exact_number(lat)
            && exact_number(lon)
            && lat.ge(-90)?
            && lat.le(90)?
            && lon.ge(-180)?
            && lon.le(180)?)
    }
    fn number<'py>(
        &self,
        value: Obj<'py>,
        default: Obj<'py>,
        lo: Obj<'py>,
        hi: Obj<'py>,
    ) -> PyResult<Obj<'py>> {
        if !exact_number(&value) {
            return Ok(default);
        }
        if value.gt(&hi)? {
            Ok(hi)
        } else if value.lt(&lo)? {
            Ok(lo)
        } else if value.ge(&lo)? && value.le(&hi)? {
            Ok(value)
        } else {
            Ok(default)
        }
    }
    fn area(&self, lat: f64, lon: f64, country: &str) -> &'static str {
        core::area((lat, lon), country)
    }
    fn plan(
        &self,
        lat: f64,
        lon: f64,
        sources: Vec<String>,
        country: &str,
        rb_host: &str,
    ) -> Vec<Request> {
        core::plan(
            (lat, lon),
            &sources,
            country,
            rb_host,
            &self.base,
            &self.query,
        )
    }
    fn rb_country(&self, host: &str, country: &str) -> Option<String> {
        core::rb_country(host, country)
    }
    fn channels(&self, ident: &str) -> String {
        core::channels(ident)
    }
    fn tunein(
        &self,
        towns: &Bound<'_, PyList>,
        calls: &Bound<'_, PyList>,
        country: &str,
    ) -> PyResult<Vec<String>> {
        let (rows, col) = if towns.is_empty() {
            (calls, 2)
        } else {
            (towns, 0)
        };
        let mut names = rows
            .iter()
            .take(2)
            .map(|v| v.get_item(col)?.extract::<String>())
            .collect::<PyResult<Vec<_>>>()?;
        if names.is_empty() {
            names.push(country.to_owned())
        }
        Ok(core::tunein(&names))
    }
    fn mounts(&self, calls: &Bound<'_, PyList>) -> PyResult<Vec<(String, String, String, bool)>> {
        // Only the first four distinct FCC calls are eligible. Avoid copying
        // the remaining directory into a second dictionary to deduplicate.
        let mut unique = Vec::with_capacity(4);
        for row in calls.iter() {
            let entry = row.extract::<(String, bool, String)>()?;
            if !unique.contains(&entry) {
                unique.push(entry);
            }
            if unique.len() == 4 {
                break;
            }
        }
        Ok(unique
            .into_iter()
            .filter_map(|(call, am, _)| {
                let (mount, base) = core::mount(&call, am)?;
                Some((
                    format!(
                        "https://playerservices.streamtheworld.com/api/livestream-redirect/{mount}"
                    ),
                    mount,
                    base,
                    am,
                ))
            })
            .collect())
    }

    fn fcc_tiles(
        &self,
        manifest: &Obj<'_>,
        lat: f64,
        lon: f64,
        night: bool,
        far_centre: Option<Point>,
    ) -> PyResult<Vec<Tile>> {
        let py = manifest.py();
        let unknown = || PyValueError::new_err("unknown FCC pack format");
        let data = manifest.cast::<PyDict>().map_err(|_| unknown())?;
        if !data.get_item("format")?.ok_or_else(unknown)?.eq(2)? {
            return Err(unknown());
        }
        let built = data
            .get_item("built")?
            .and_then(|v| v.extract::<String>().ok())
            .filter(|v| core::build_date(v))
            .ok_or_else(|| PyValueError::new_err("invalid FCC build"))?;
        let tiles = data
            .get_item("tiles")?
            .and_then(|v| v.cast_into::<PyList>().ok())
            .filter(|v| v.len() <= core::TILE_COUNT)
            .ok_or_else(|| PyValueError::new_err("oversize FCC tile index"))?;
        let here = position((lat, lon));
        let far = position(far_centre.unwrap_or((lat, lon)));
        let mut selection = Selection::default();
        for entry in tiles.iter() {
            let e = entry
                .cast::<PyDict>()
                .map_err(|_| PyValueError::new_err("invalid FCC tile entry"))?;
            // Borrow the tile ID and digest. Only retained shards need a copy.
            let tile = e.get_item(intern!(py, "tile"))?;
            let sha = e.get_item(intern!(py, "sha256"))?;
            let tile = tile
                .as_ref()
                .and_then(|v| v.extract::<&str>().ok())
                .unwrap_or("");
            let sha = sha
                .as_ref()
                .and_then(|v| v.extract::<&str>().ok())
                .unwrap_or("");
            let size = e
                .get_item(intern!(py, "bytes"))?
                .filter(|v| v.is_exact_instance_of::<PyInt>())
                .and_then(|v| v.extract::<u64>().ok())
                .unwrap_or(0);
            selection
                .add(tile, size, sha, night, |distant, ll| {
                    let origin = if distant { far } else { here };
                    Some(origin?.distance_km(position(ll)?))
                })
                .map_err(PyValueError::new_err)?;
        }
        Ok(selection.finish(&self.base, &built))
    }

    fn newest_generation(
        &self,
        py: Python<'_>,
        folder: PathBuf,
        before: Option<String>,
        built: String,
    ) -> Option<String> {
        py.detach(|| core::newest(&folder, before.as_deref(), &built))
    }
    fn revision(&self, built: &str, digest: &str, latest: Option<&str>) -> String {
        core::revision(built, digest, latest)
    }
    fn matches_generation(&self, name: &str, digest: &str) -> bool {
        core::generation(name).is_some_and(|(_, _, sha)| sha == digest)
    }
    fn game_utc<'py>(&self, tod: &Obj<'py>, wall: Obj<'py>) -> PyResult<Obj<'py>> {
        let fields = || -> PyResult<Option<f64>> {
            let d = tod.cast::<PyDict>()?.as_any();
            Ok(core::game_utc(
                d.get_item("y")?.extract()?,
                d.get_item("mo")?.extract()?,
                d.get_item("d")?.extract()?,
                d.get_item("t")?.extract()?,
                d.get_item("u")?.extract()?,
            ))
        };
        Ok(match fields() {
            Ok(Some(value)) => value.into_pyobject(tod.py())?.into_any(),
            _ => wall,
        })
    }
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("RADIO_DIRECTORY_ABI", 1)?;
    m.add_class::<RadioDirectory>()
}
