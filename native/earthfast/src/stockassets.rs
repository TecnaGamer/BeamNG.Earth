//! Private stock preparation, shared by the launcher and installer. The host
//! supplies ZipFile readers, the existing encoders and the JSON wire format.
mod core;
use pyo3::{
    exceptions::PyValueError,
    prelude::*,
    types::{PyBytes, PyDict, PyList},
};
use std::{
    fs,
    path::{Path, PathBuf},
};

fn json<'py>(obj: &Bound<'py, PyDict>, sorted: bool) -> PyResult<Bound<'py, PyBytes>> {
    let py = obj.py();
    let options = PyDict::new(py);
    options.set_item("sort_keys", sorted)?;
    Ok(py
        .import("json")?
        .call_method("dumps", (obj,), Some(&options))?
        .call_method0("encode")?
        .cast_into::<PyBytes>()?)
}

fn cached(dir: &Path, identity: &Bound<PyDict>, expected: &[String]) -> PyResult<bool> {
    let py = identity.py();
    let Ok(text) = py.detach(|| fs::read_to_string(dir.join(core::STAMP))) else {
        return Ok(false);
    };
    let stamp = match py.import("json")?.call_method1("loads", (text,)) {
        Ok(s) => s,
        Err(e) if e.is_instance_of::<PyValueError>(py) => return Ok(false),
        Err(e) => return Err(e),
    };
    let Ok(stamp) = stamp.cast::<PyDict>() else {
        return Ok(false);
    };
    if !stamp.call_method1("get", ("identity",))?.eq(identity)? {
        return Ok(false);
    }
    let outputs = stamp.call_method1("get", ("outputs",))?;
    let Ok(outputs) = outputs.cast::<PyDict>() else {
        return Ok(false);
    };
    if outputs.len() != expected.len() {
        return Ok(false);
    }
    let mut checks = Vec::with_capacity(expected.len());
    for name in expected {
        // Exact key set. Never treat a name from the stamp as a path.
        let Some(hash) = outputs
            .get_item(name)?
            .and_then(|v| v.extract::<String>().ok())
        else {
            return Ok(false);
        };
        checks.push((name.clone(), hash));
    }
    Ok(py.detach(|| core::valid(dir, &checks)))
}

fn publish(dir: &Path, identity: &Bound<PyDict>, outputs: &Bound<PyDict>) -> PyResult<()> {
    let py = identity.py();
    let files: Vec<_> = outputs
        .iter()
        .map(|(name, body)| Ok((name.extract::<String>()?, body.cast_into::<PyBytes>()?)))
        .collect::<PyResult<_>>()?;
    let refs: Vec<_> = files
        .iter()
        .map(|(k, v)| (k.as_str(), v.as_bytes()))
        .collect();
    let hashes = PyDict::new(py);
    for &(name, data) in &refs {
        hashes.set_item(name, py.detach(|| core::digest(data)))?;
    }
    let stamp = PyDict::new(py);
    stamp.set_item("identity", identity)?;
    stamp.set_item("outputs", hashes)?;
    let raw = json(&stamp, false)?;
    let bytes = raw.as_bytes();
    py.detach(|| core::publish(dir, &refs, bytes))?;
    Ok(())
}

fn member<'py>(
    archive: &Bound<'py, PyAny>,
    path: String,
    members: &Bound<PyDict>,
    key: &str,
) -> PyResult<Bound<'py, PyAny>> {
    let info = archive.call_method1("getinfo", (path,))?;
    members.set_item(
        key,
        PyList::new(
            archive.py(),
            [info.getattr("CRC")?, info.getattr("file_size")?],
        )?,
    )?;
    Ok(info)
}

struct Stock<'a, 'py> {
    dir: &'a Path,
    api: &'a Bound<'py, PyAny>,
    encoder: &'a Bound<'py, PyAny>,
    open: &'a Bound<'py, PyAny>,
}

impl Stock<'_, '_> {
    fn models(&self) -> PyResult<()> {
        let py = self.api.py();
        let identity = PyDict::new(py);
        let members = PyDict::new(py);
        identity.set_item("recipe", "cliff-models-2")?;
        identity.set_item("members", &members)?;
        let mut sources = Vec::new();
        let mut expected = vec!["models.json".to_string()];
        for (level, names) in self.api.getattr("MODEL_SOURCES")?.cast::<PyDict>()?.iter() {
            let level: String = level.extract()?;
            let archive = self.open.call1((format!("content/levels/{level}.zip"),))?;
            for name in names.try_iter()? {
                let name: String = name?.extract()?;
                let path = format!("levels/{level}/art/shapes/rocks/{name}.cdae");
                let info = member(&archive, path, &members, &name)?;
                expected.push(format!("{name}.cdae"));
                sources.push((name, archive.clone(), info));
            }
        }
        if cached(self.dir, &identity, &expected)? {
            // A ZIP can have intact metadata but a damaged payload. Preserve
            // ZipFile's CRC check without retaining the raw models in memory.
            for (_, archive, info) in sources {
                self.api
                    .call_method1("_check_member", (archive, info, core::CHUNK))?;
            }
            return Ok(());
        }
        let outputs = PyDict::new(py);
        let manifest = PyDict::new(py);
        for (name, archive, info) in sources {
            let plain = self
                .encoder
                .call_method1("cdae_unpack", (archive.call_method1("read", (info,))?,))?;
            let plain = py.get_type::<PyBytes>().call1((plain,))?;
            let spec = PyDict::new(py);
            spec.set_item("bytes", plain.len()?)?;
            spec.set_item("slots", self.api.call_method1("model_slots", (&plain,))?)?;
            manifest.set_item(&name, spec)?;
            outputs.set_item(format!("{name}.cdae"), plain)?;
        }
        let index = PyDict::new(py);
        let hash = core::digest(json(&identity, true)?.as_bytes());
        index.set_item("cacheKey", &hash[..16])?;
        index.set_item("models", manifest)?;
        outputs.set_item("models.json", json(&index, true)?)?;
        publish(self.dir, &identity, &outputs)
    }

    fn maps(&self, ground: bool) -> PyResult<()> {
        let py = self.api.py();
        let encoder = self.encoder;
        let method = if ground {
            "cliff_ground_maps"
        } else {
            "cliff_contact_color_factor"
        };
        if !encoder.hasattr(method)? {
            return Err(PyValueError::new_err(
                "native module needs rebuilding for private cliff maps",
            ));
        }
        let archive = self.open.call1(("content/assets/materials/terrain.zip",))?;
        let prefix: String = self.api.getattr("PREFIX")?.extract()?;
        let copies: Vec<(String, String)> = if ground {
            vec![("_nm.normal.dds".into(), "normal.dds".into())]
        } else {
            self.api
                .getattr("COPIES")?
                .cast::<PyDict>()?
                .items()
                .extract()?
        };
        let (recipe, sources, derived): (String, &[&str], &[&str]) = if ground {
            (
                "cliff-ground-1".into(),
                &["_b.png", "_ao.png", "_r.png"],
                &["detail.data.dds", "ao.data.dds", "roughness.data.dds"],
            )
        } else {
            (
                self.api.getattr("RECIPE")?.extract()?,
                &["_h.png", "_b.png"],
                &[
                    "coverage.data.dds",
                    "threshold.data.dds",
                    "contact.materials.json",
                ],
            )
        };
        let members = PyDict::new(py);
        let mut expected = Vec::new();
        for (suffix, name) in &copies {
            member(&archive, format!("{prefix}{suffix}"), &members, suffix)?;
            expected.push(name.clone());
        }
        for suffix in sources {
            member(&archive, format!("{prefix}{suffix}"), &members, suffix)?;
        }
        expected.extend(derived.iter().map(|s| s.to_string()));
        let identity = PyDict::new(py);
        identity.set_item("recipe", recipe)?;
        identity.set_item("encoder", encoder.getattr("TEXDDS_ID")?)?;
        identity.set_item("members", members)?;
        if cached(self.dir, &identity, &expected)? {
            return Ok(());
        }
        let read = |suffix: &str| archive.call_method1("read", (format!("{prefix}{suffix}"),));
        let outputs = PyDict::new(py);
        for (suffix, name) in copies {
            let data = read(&suffix)?;
            if !data.cast::<PyBytes>()?.as_bytes().starts_with(b"DDS ") {
                return Err(PyValueError::new_err(
                    "stock contact maps are not DDS textures",
                ));
            }
            outputs.set_item(name, data)?;
        }
        if ground {
            let maps = encoder.call_method1(
                "cliff_ground_maps",
                (read(sources[0])?, read(sources[1])?, read(sources[2])?),
            )?;
            for (i, key) in derived.iter().enumerate() {
                outputs.set_item(key, maps.get_item(i)?)?;
            }
        } else {
            let maps = encoder.call_method1("cliff_contact_maps", (read(sources[0])?,))?;
            let factor =
                encoder.call_method1("cliff_contact_color_factor", (read(sources[1])?,))?;
            outputs.set_item(derived[0], maps.get_item(0)?)?;
            outputs.set_item(derived[1], maps.get_item(1)?)?;
            outputs.set_item(
                derived[2],
                self.api.call_method1("_material_bytes", (factor,))?,
            )?;
        }
        publish(self.dir, &identity, &outputs)
    }
}

#[pyfunction]
fn stock_prepare<'py>(
    target: PathBuf,
    kind: &str,
    api: &Bound<'py, PyAny>,
    encoder: &Bound<'py, PyAny>,
    open: &Bound<'py, PyAny>,
) -> PyResult<()> {
    let stock = Stock {
        dir: &target,
        api,
        encoder,
        open,
    };
    match kind {
        "models" => stock.models(),
        "ground" => stock.maps(true),
        "contact" => stock.maps(false),
        _ => Err(PyValueError::new_err("unknown stock recipe")),
    }
}

pub fn register(m: &Bound<PyModule>) -> PyResult<()> {
    m.add("STOCK_ASSETS_ABI", 1)?;
    m.add_function(wrap_pyfunction!(stock_prepare, m)?)?;
    Ok(())
}
