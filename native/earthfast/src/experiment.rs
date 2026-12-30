//! Experimental page adapter. Read only the named settings and switches,
//! including when the mapping is a live os.environ rather than a dict.
mod core;
use core::{Env, Feature};
use pyo3::{
    exceptions::{PyKeyError, PyValueError},
    prelude::*,
    types::{PyBool, PyDict, PyFloat, PyInt, PyString},
};

struct Environment<'a, 'py>(&'a Bound<'py, PyAny>);
impl<'py> Environment<'_, 'py> {
    fn raw(&self, k: &str) -> PyResult<Bound<'py, PyAny>> {
        self.0.call_method1("get", (k,))
    }
}
impl Env for Environment<'_, '_> {
    type Error = PyErr;
    fn unknown(&self, k: &str) -> PyErr {
        PyKeyError::new_err(k.to_owned())
    }
    fn get(&self, k: &str) -> PyResult<String> {
        if k == "BNE_HRDEM" {
            let v = self.0.call_method1("get", (k, "1"))?;
            return Ok(if v.ne("0")? { "" } else { "0" }.to_string());
        }
        let v = self.raw(k)?;
        if v.is_none() {
            return Ok(String::new());
        }
        Ok(v.str()?.to_string_lossy().into_owned())
    }
    fn numeric(&self, k: &str) -> PyResult<bool> {
        let v = self.raw(k)?;
        if !v.is_truthy()? {
            return Ok(false);
        }
        let py = self.0.py();
        match py.get_type::<PyFloat>().call1((v,)) {
            Ok(x) => x.ne(0),
            Err(e) if e.is_instance_of::<PyValueError>(py) => Ok(false),
            Err(e) => Err(e),
        }
    }
    fn set_default(&self, k: &str, value: &str) -> PyResult<()> {
        self.0.call_method1("setdefault", (k, value))?;
        Ok(())
    }
}

fn version(d: &Bound<'_, PyAny>) -> PyResult<Option<f64>> {
    let Ok(settings) = d.cast::<PyDict>() else {
        return Ok(None);
    };
    let Some(v) = settings.get_item("version")? else {
        return Ok(None);
    };
    if v.is_instance_of::<PyBool>()
        || !(v.is_instance_of::<PyFloat>() || v.is_instance_of::<PyInt>())
    {
        return Ok(None);
    }
    Ok(v.extract::<f64>().ok().filter(|x| x.is_finite()))
}

fn boolean(v: &Bound<'_, PyAny>) -> PyResult<Option<bool>> {
    if v.is_exact_instance_of::<PyBool>() {
        return v.extract().map(Some);
    }
    if v.is_instance_of::<PyString>() {
        if v.eq("true")? {
            return Ok(Some(true));
        }
        if v.eq("false")? {
            return Ok(Some(false));
        }
    }
    if v.is_exact_instance_of::<PyInt>() || v.is_exact_instance_of::<PyFloat>() {
        if v.eq(1)? {
            return Ok(Some(true));
        }
        if v.eq(0)? {
            return Ok(Some(false));
        }
    }
    Ok(None)
}

struct Settings<'a, 'py> {
    saved: Option<&'a Bound<'py, PyDict>>,
    version: f64,
    defaults: &'a Bound<'py, PyDict>,
    since: &'a Bound<'py, PyDict>,
}
impl<'a, 'py> Settings<'a, 'py> {
    fn new(
        d: &'a Bound<'py, PyAny>,
        defaults: &'a Bound<'py, PyDict>,
        since: &'a Bound<'py, PyDict>,
    ) -> PyResult<Self> {
        Ok(Self {
            saved: d.cast::<PyDict>().ok(),
            version: version(d)?.unwrap_or(1.),
            defaults,
            since,
        })
    }
    fn value(&self, id: &str) -> PyResult<bool> {
        let saved = match self.saved {
            Some(d) => d.get_item(id)?.map(|v| boolean(&v)).transpose()?.flatten(),
            None => None,
        };
        let number =
            |d: &Bound<'_, PyDict>| d.get_item(id)?.map(|n| n.extract::<f64>()).transpose();
        Ok(core::enabled(
            saved,
            self.version,
            number(self.defaults)?,
            number(self.since)?,
        ))
    }
}

#[pyclass(frozen, module = "earthfast")]
struct ExperimentRules {
    features: Vec<Feature>,
}

impl ExperimentRules {
    fn find(&self, id: &str) -> PyResult<&Feature> {
        self.features
            .iter()
            .find(|f| f.id == id)
            .ok_or_else(|| PyKeyError::new_err(id.to_owned()))
    }
    fn active(&self, settings: &Settings<'_, '_>, f: &Feature) -> PyResult<bool> {
        Ok(settings.value(&f.id)?
            && match f.parent {
                None => true,
                Some(i) => settings.value(&self.features[i].id)?,
            })
    }
}

#[pymethods]
impl ExperimentRules {
    #[new]
    fn new(rows: Vec<(String, Bound<'_, PyDict>, Option<String>)>) -> PyResult<Self> {
        let mut features = Vec::<Feature>::with_capacity(rows.len());
        for (id, values, needs) in rows {
            let parent = needs
                .map(|p| {
                    features
                        .iter()
                        .position(|f| f.id == p)
                        .ok_or_else(|| PyValueError::new_err(format!("{id} must follow {p}")))
                })
                .transpose()?;
            let fields = values
                .iter()
                .map(|(k, v)| Ok((k.extract()?, v.extract()?)))
                .collect::<PyResult<Vec<(String, String)>>>()?;
            if let Some((k, _)) = fields.iter().find(|(k, _)| !core::known(k)) {
                return Err(PyValueError::new_err(format!(
                    "{id}: {k} has no reader in experiment/core.rs rule()"
                )));
            }
            features.push(Feature { id, fields, parent });
        }
        Ok(Self { features })
    }

    fn file_version<'py>(&self, d: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
        Ok(match version(d)? {
            Some(v) => v.into_pyobject(d.py())?.into_any(),
            None => 1_i32.into_pyobject(d.py())?.into_any(),
        })
    }
    fn saved_bool(&self, v: &Bound<'_, PyAny>) -> PyResult<Option<bool>> {
        boolean(v)
    }
    fn saved_enum<'py>(
        &self,
        v: &Bound<'py, PyAny>,
        values: &Bound<'_, PyAny>,
    ) -> PyResult<Option<Bound<'py, PyAny>>> {
        Ok((v.is_instance_of::<PyString>() && values.contains(v)?).then(|| v.clone()))
    }
    fn value(
        &self,
        d: &Bound<'_, PyAny>,
        id: &str,
        defaults: &Bound<'_, PyDict>,
        since: &Bound<'_, PyDict>,
        effective: bool,
    ) -> PyResult<bool> {
        let settings = Settings::new(d, defaults, since)?;
        if effective {
            if let Ok(f) = self.find(id) {
                return self.active(&settings, f);
            }
        }
        settings.value(id)
    }
    fn settings<'py>(
        &self,
        d: &Bound<'py, PyAny>,
        defaults: &Bound<'py, PyDict>,
        since: &Bound<'py, PyDict>,
        environment: bool,
    ) -> PyResult<Bound<'py, PyDict>> {
        let settings = Settings::new(d, defaults, since)?;
        let out = PyDict::new(d.py());
        for f in &self.features {
            let enabled = self.active(&settings, f)?;
            if !environment {
                out.set_item(&f.id, enabled)?
            } else if enabled {
                for (k, v) in &f.fields {
                    out.set_item(k, v)?
                }
            }
        }
        Ok(out)
    }
    fn chosen(
        &self,
        d: &Bound<'_, PyAny>,
        defaults: &Bound<'_, PyDict>,
        since: &Bound<'_, PyDict>,
    ) -> PyResult<Vec<String>> {
        let settings = Settings::new(d, defaults, since)?;
        let mut out = Vec::new();
        for f in &self.features {
            if self.active(&settings, f)? {
                out.push(f.id.clone())
            }
        }
        Ok(out)
    }
    fn apply(
        &self,
        env: &Bound<'_, PyAny>,
        d: &Bound<'_, PyAny>,
        defaults: &Bound<'_, PyDict>,
        since: &Bound<'_, PyDict>,
    ) -> PyResult<Vec<String>> {
        let settings = Settings::new(d, defaults, since)?;
        Ok(
            core::apply(&self.features, &Environment(env), |id| settings.value(id))?
                .into_iter()
                .map(str::to_owned)
                .collect(),
        )
    }
    fn fixed(
        &self,
        env: &Bound<'_, PyAny>,
        base: &Bound<'_, PyAny>,
        d: &Bound<'_, PyAny>,
        defaults: &Bound<'_, PyDict>,
        since: &Bound<'_, PyDict>,
    ) -> PyResult<Vec<String>> {
        let settings = Settings::new(d, defaults, since)?;
        let env = Environment(env);
        let base = Environment(base);
        let ids = core::fixed(
            &self.features,
            &env,
            |id| settings.value(id),
            |k, want| Ok(base.raw(k)?.is_truthy()? || env.raw(k)?.ne(want)?),
        )?;
        Ok(ids.into_iter().map(str::to_owned).collect())
    }
    fn env_on(&self, env: &Bound<'_, PyAny>, key: &str) -> PyResult<bool> {
        Environment(env).on(key)
    }
    fn env_value(&self, env: &Bound<'_, PyAny>, id: &str, effective: bool) -> PyResult<bool> {
        let f = self.find(id)?;
        if effective {
            f.effective(&self.features, &Environment(env))
        } else {
            f.value(&Environment(env))
        }
    }
    fn env_view<'py>(&self, env: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyDict>> {
        let out = PyDict::new(env.py());
        for f in &self.features {
            out.set_item(&f.id, f.effective(&self.features, &Environment(env))?)?
        }
        Ok(out)
    }
    fn road_state_eligible(&self, env: &Bound<'_, PyAny>) -> PyResult<bool> {
        Environment(env).road_gate()
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("EXPERIMENT_ABI", 1)?;
    m.add_class::<ExperimentRules>()
}
