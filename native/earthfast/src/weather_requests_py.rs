//! Temporary conversion between Python's weather schema and native requests.
use crate::weather_requests as requests;
use pyo3::{
    prelude::*,
    types::{PyFloat, PyInt},
};

#[pyclass(frozen, module = "earthfast")]
struct WeatherRequests(requests::Requests);

fn coordinate(out: &mut String, v: &Bound<'_, PyAny>) -> PyResult<()> {
    if v.is_exact_instance_of::<PyFloat>() || v.is_exact_instance_of::<PyInt>() {
        requests::coordinate(out, v.extract()?);
    } else {
        // Respect the format protocol for NumPy scalars and its errors.
        out.push_str(
            &v.call_method1("__format__", (".4f",))?
                .extract::<String>()?,
        );
    }
    Ok(())
}

fn integer(v: &Bound<'_, PyAny>) -> PyResult<i64> {
    v.py().get_type::<PyInt>().call1((v,))?.extract()
}

impl WeatherRequests {
    fn location(&self, lat: &Bound<'_, PyAny>, lon: &Bound<'_, PyAny>) -> PyResult<String> {
        self.0
            .location(|axis, out| coordinate(out, [lat, lon][axis]))
    }
}

#[pymethods]
impl WeatherRequests {
    #[new]
    fn new(api: &str, current: &str, hourly: &str, hist: &str, snow: &str, hours: i64) -> Self {
        Self(requests::Requests::new(
            api, current, hourly, hist, snow, hours,
        ))
    }
    fn current(
        &self,
        lat: &Bound<'_, PyAny>,
        lon: &Bound<'_, PyAny>,
        history: &Bound<'_, PyAny>,
    ) -> PyResult<String> {
        Ok(self
            .0
            .current(self.location(lat, lon)?, history.is_truthy()?))
    }
    fn hourly(
        &self,
        lat: &Bound<'_, PyAny>,
        lon: &Bound<'_, PyAny>,
        past: &Bound<'_, PyAny>,
        ahead: &Bound<'_, PyAny>,
    ) -> PyResult<String> {
        Ok(self
            .0
            .hourly(self.location(lat, lon)?, integer(past)?, integer(ahead)?))
    }
    fn batch(
        &self,
        points: &Bound<'_, PyAny>,
        past: &Bound<'_, PyAny>,
        ahead: &Bound<'_, PyAny>,
    ) -> PyResult<String> {
        let url = self.0.location::<PyErr>(|axis, out| {
            for (i, p) in points.try_iter()?.enumerate() {
                if i > 0 {
                    out.push(',');
                }
                coordinate(out, &p?.get_item(axis)?)?;
            }
            Ok(())
        })?;
        Ok(self.0.hourly(url, integer(past)?, integer(ahead)?))
    }
    #[staticmethod]
    fn weight(locations: f64, variables: f64, hours: f64) -> f64 {
        requests::weight(locations, variables, hours)
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("WEATHER_REQUEST_ABI", 1)?;
    m.add_class::<WeatherRequests>()
}
