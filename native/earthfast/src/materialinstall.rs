//! Install missing terrain textures in archive order. Python supplies ZIP
//! decoding, image conversion and the platform-specific atomic replacement.
mod core;
use pyo3::{
    exceptions::PyException,
    prelude::*,
    types::{PyDict, PyList, PyString},
};
use std::{collections::BTreeMap, fs, path::PathBuf};

struct Job {
    output: String,
    member: String,
    kind: String,
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn terrain_install(
    py: Python<'_>,
    textures: &Bound<'_, PyDict>,
    directory: PathBuf,
    game: PathBuf,
    version: u32,
    open: &Bound<'_, PyAny>,
    convert: &Bound<'_, PyAny>,
    replace: &Bound<'_, PyAny>,
    warn: &Bound<'_, PyAny>,
) -> PyResult<Vec<String>> {
    let stamp = directory.join(format!("v{version}"));
    let outputs = textures.keys().extract::<Vec<String>>()?;
    let missing = py.detach(|| {
        let mut outputs = outputs;
        if stamp.exists() {
            outputs.retain(|name| !directory.join(name).exists());
        }
        outputs
    });
    let mut completed = Vec::new();
    if missing.is_empty() {
        return Ok(completed);
    }
    let mut archives: BTreeMap<Vec<String>, Vec<Job>> = BTreeMap::new();
    for output in missing {
        let (member, kind, archive) =
            textures
                .as_any()
                .get_item(&output)?
                .extract::<(String, String, Vec<String>)>()?;
        archives.entry(archive).or_default().push(Job {
            output,
            member,
            kind,
        });
    }
    let mut ok = true;
    for (parts, jobs) in archives {
        let path = game.join(parts.iter().collect::<PathBuf>());
        let install = || -> PyResult<()> {
            py.detach(|| fs::create_dir_all(&directory))?;
            let zip = open.call1((&path,))?;
            let result = (|| -> PyResult<()> {
                let mut members = core::Members::requested(jobs.iter().map(|j| j.member.as_str()));
                for name in zip.call_method0("namelist")?.cast::<PyList>()?.iter() {
                    members.observe(name.cast::<PyString>()?.to_str()?);
                }
                for job in jobs {
                    let Some(name) = members.lookup(&job.member) else {
                        warn.call1(("terrain textures: %s not in %s", job.member, &path))?;
                        continue;
                    };
                    let temp = directory.join(format!("{}.tmp", job.output));
                    let data = zip.call_method1("read", (name,))?;
                    convert
                        .call1((data, job.kind))?
                        .call_method1("save", (&temp, "PNG"))?;
                    replace.call1((temp, directory.join(&job.output)))?;
                    completed.push(job.output);
                }
                Ok(())
            })();
            zip.call_method0("close")?;
            result
        };
        if let Err(err) = install() {
            if !err.is_instance_of::<PyException>(py) {
                return Err(err);
            }
            warn.call1(("terrain textures from %s: %s", &path, err.value(py)))?;
            ok = false;
        }
    }
    if ok {
        let _ = py.detach(|| fs::File::create(stamp));
    }
    Ok(completed)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("MATERIAL_INSTALL_ABI", 1)?;
    m.add_function(wrap_pyfunction!(terrain_install, m)?)
}
