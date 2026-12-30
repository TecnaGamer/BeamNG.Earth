//! CPU evidence adapters. OS reads and affinity writes stay with the host.
//! Preserve the order of callbacks, evidence maps and fallback diagnostics.
mod core;
mod windows;
mod windows_host;
use core::{Groups, Id, Ratio, Record};
use pyo3::{
    exceptions::PyValueError,
    prelude::*,
    types::{PyBool, PyDict, PyList, PySet},
};
use std::collections::{HashMap, HashSet};
mod topology;
mod topology_host;
type Obj<'py> = Bound<'py, PyAny>;
type Map<'py> = Bound<'py, PyDict>;
type Caps = (Option<Vec<f64>>, String);
type Rows = Vec<((usize, usize), Vec<Id>)>;
type Decision<'py> = (&'static str, String, Option<Obj<'py>>, Option<Caps>);
const CAPACITY_PATH: &str = "/sys/devices/system/cpu/cpu{}/cpu_capacity";

fn ids(cpus: &Obj<'_>) -> PyResult<HashSet<Id>> {
    cpus.try_iter()?.map(|v| v?.extract()).collect()
}
fn groups(rows: &Obj<'_>) -> PyResult<Groups> {
    rows.try_iter()?
        .map(|row| row?.get_item(1)?.extract())
        .collect()
}
fn from_masks(masks: &[u64], usable: Option<&HashSet<Id>>) -> Rows {
    core::masks(masks, usable)
        .into_iter()
        .enumerate()
        .map(|(i, row)| ((0, i), row))
        .collect()
}
fn core_caps(rows: &Groups, det: &Obj<'_>) -> PyResult<Caps> {
    let mut src = det.getattr("source")?.extract::<String>()?;
    if !det.getattr("ok")?.is_truthy()? {
        return Ok((None, src));
    }
    let values = det.getattr("per_cpu")?.extract::<HashMap<Id, f64>>()?;
    let labels = det
        .getattr("labels")?
        .extract::<Option<HashMap<Id, String>>>()?;
    let masks = det.getattr("cores")?.extract::<Option<Vec<u64>>>()?;
    let (caps, why) = core::caps(rows, &values, labels.as_ref(), masks.as_deref());
    src.push_str(why);
    Ok((caps, src))
}
fn ratio(v: &Obj<'_>) -> PyResult<Ratio> {
    if let Ok(n) = v.extract::<u64>() {
        return Ok(Ratio(n, 1));
    }
    let (a, b) = v.call_method0("as_integer_ratio")?.extract()?;
    Ok(Ratio(a, b))
}

#[pyclass(frozen, module = "earthfast")]
struct CpuDetection;
#[pymethods]
impl CpuDetection {
    #[staticmethod]
    fn cpu_list(text: &Obj<'_>, limit: Id) -> Option<Vec<Id>> {
        core::cpu_list(text.extract::<&str>().ok()?, limit)
    }
    #[staticmethod]
    fn sentinel(key: &Obj<'_>) -> PyResult<bool> {
        if !key.is_none() {
            for part in key.try_iter()? {
                if part?.lt(0)? {
                    return Ok(true);
                }
            }
        }
        Ok(false)
    }
    #[staticmethod]
    fn linux<'py>(
        cpus: &Obj<'py>,
        read: &Obj<'py>,
        labels: &Obj<'py>,
        pmu: &Obj<'py>,
        numbers: &Obj<'py>,
        tiers: &Obj<'py>,
    ) -> PyResult<(Map<'py>, String)> {
        let one = || Ok((PyDict::new(cpus.py()), "one class".to_string()));
        let mut selected = ids(cpus)?.into_iter().collect::<Vec<_>>();
        if selected.is_empty() {
            return one();
        }
        selected.sort_unstable();
        let ordered = PyList::new(cpus.py(), selected)?;
        // Ambiguous PMU evidence is an explicit refusal, never absence.
        let (worth, source) = pmu
            .call1((&ordered, read, labels))?
            .extract::<(Option<Map<'_>>, String)>()?;
        if let Some(worth) = worth {
            return Ok((worth, source));
        }
        let vals = numbers.call1((&ordered, read, CAPACITY_PATH))?;
        if !vals.is_truthy()? {
            return one();
        }
        Ok(tiers.call1((vals,))?.extract()?)
    }
    #[staticmethod]
    fn numbers<'py>(
        texts: &Map<'py>,
        fmt: &Obj<'py>,
        error: &Obj<'py>,
        scale: Id,
    ) -> PyResult<Option<Map<'py>>> {
        if texts.values().iter().all(|v| v.is_none()) {
            return Ok(None);
        }
        let out = PyDict::new(texts.py());
        for (cpu, raw) in texts.iter() {
            let value = raw
                .extract::<&str>()
                .ok()
                .and_then(|s| core::capacity(s, scale));
            let Some(value) = value else {
                let path = fmt.call_method1("format", (&cpu,))?;
                let reason = if raw.is_none() {
                    "absent while others are present"
                } else {
                    "malformed"
                };
                return Err(PyErr::from_value(
                    error.call1((format!("{path}: {reason}"),))?,
                ));
            };
            out.set_item(cpu, value)?;
        }
        Ok(Some(out))
    }
    #[staticmethod]
    fn pmu<'py>(
        cpus: &Obj<'py>,
        texts: &Map<'py>,
        read: &Obj<'py>,
        numbers: &Obj<'py>,
        labels: &Obj<'py>,
        settings: (Id, f64, f64, f64),
    ) -> PyResult<(Option<Map<'py>>, String)> {
        let py = cpus.py();
        let (limit, slow, low, ceiling) = settings;
        if texts.values().iter().all(|v| v.is_none()) {
            return Ok((None, String::new()));
        }
        let unclear = || {
            Ok((
                Some(PyDict::new(py)),
                "hybrid PMU lists unclear".to_string(),
            ))
        };
        let mut lists = Vec::new();
        for text in texts.values().iter() {
            if text.is_none() {
                lists.push(vec![]);
            } else if let Some(ids) = Self::cpu_list(&text, limit) {
                lists.push(ids);
            } else {
                return unclear();
            }
        }
        let want = ids(cpus)?;
        if !core::pmu(&lists, &want) {
            return unclear();
        }
        let wanted = PySet::new(py, cpus.try_iter()?.collect::<PyResult<Vec<_>>>()?)?;
        let mut source = Vec::new();
        let mut values = Vec::with_capacity(want.len());
        let tags = PyDict::new(py);
        for ((name, _), listed) in texts.iter().zip(lists) {
            // Preserve Python's intersection order for sparse CPU masks.
            let part = PySet::new(py, listed)?.call_method1("__and__", (&wanted,))?;
            if !part.is_truthy()? {
                continue;
            }
            let key = name.extract::<String>()?;
            let value = match key.as_str() {
                "cpu_core" => 1.,
                "cpu_atom" => slow,
                _ => low,
            };
            source.push(key);
            for id in part.try_iter()? {
                let id = id?.extract::<Id>()?;
                values.push((id, value));
                tags.set_item(id, &name)?;
            }
        }
        let mut sorted = want.into_iter().collect::<Vec<_>>();
        sorted.sort_unstable();
        let nums = numbers.call1((sorted, read, CAPACITY_PATH))?;
        if nums.is_truthy()? {
            core::refine(&mut values, &nums.extract()?, ceiling);
        }
        if !labels.is_none() {
            labels.call_method1("update", (&tags,))?;
        }
        let out = PyDict::new(py);
        for (id, w) in values {
            out.set_item(id, w)?;
        }
        Ok((Some(out), source.join("/")))
    }
    #[staticmethod]
    fn tiers<'py>(
        values: &Map<'py>,
        scale: u64,
        spread: f64,
        gap: f64,
    ) -> PyResult<(Map<'py>, &'static str)> {
        if values.is_empty() {
            return Err(PyValueError::new_err("max() arg is an empty sequence"));
        }
        let q = values
            .iter()
            .map(|(_, v)| ratio(&v))
            .collect::<PyResult<Vec<_>>>()?;
        let (flags, source) = core::tiers(
            &q,
            scale,
            (spread * 100.).round() as u64,
            (gap * 100.).round() as u64,
        );
        let out = PyDict::new(values.py());
        for ((id, v), fast) in values.iter().zip(flags) {
            if fast {
                out.set_item(id, 1.)?;
            } else {
                out.set_item(id, v.call_method1("__truediv__", (scale,))?)?;
            }
        }
        Ok((out, source))
    }
    #[staticmethod]
    fn records(buf: &[u8], ptr: usize) -> Vec<Record> {
        core::records(buf, ptr)
    }
    #[staticmethod]
    fn windows(
        py: Python<'_>,
        records: Vec<Record>,
        slow: f64,
    ) -> PyResult<(Map<'_>, &'static str)> {
        let (values, src) = core::windows(&records, slow);
        let out = PyDict::new(py);
        for (id, v) in values {
            out.set_item(id, v)?;
        }
        Ok((out, src))
    }
    #[staticmethod]
    fn masks(masks: Vec<u64>, usable: &Obj<'_>) -> PyResult<Rows> {
        let filter = if usable.is_none() {
            None
        } else {
            Some(ids(usable)?)
        };
        Ok(from_masks(&masks, filter.as_ref()))
    }
    #[staticmethod]
    fn caps(cores: &Obj<'_>, det: &Obj<'_>) -> PyResult<Caps> {
        core_caps(&groups(cores)?, det)
    }
    #[staticmethod]
    fn partitions(cores: &Obj<'_>, cpus: &Obj<'_>) -> PyResult<bool> {
        Ok(core::partitions(&groups(cores)?, &ids(cpus)?))
    }
    #[staticmethod]
    fn decide<'py>(snap: &Obj<'py>, group: &Obj<'py>) -> PyResult<Decision<'py>> {
        let py = snap.py();
        let win = snap.getattr("win")?.is_truthy()?;
        let sets = snap.getattr("cpu_sets")?;
        let clear = if sets.is_instance_of::<PyBool>() {
            Some(sets.is_truthy()?)
        } else {
            None
        };
        if win && clear == Some(false) {
            return Ok(("leave", "CPU Sets on the server".into(), None, None));
        }
        let cpus = snap.getattr("cpus")?;
        if !cpus.is_truthy()? {
            return Ok(("dev", "CPU set unreadable: one class".into(), None, None));
        }
        let cpus = ids(&cpus)?;
        let mut unread = false;
        let mut unknown = false;
        let rows = if win {
            let masks = snap
                .getattr("masks")?
                .extract::<Option<Vec<u64>>>()?
                .unwrap_or_default();
            PyList::new(py, from_masks(&masks, Some(&cpus)))?.into_any()
        } else {
            let topo = snap.getattr("topo")?;
            let topo = if topo.is_truthy()? {
                topo
            } else {
                PyDict::new(py).into_any()
            };
            let rows = group.call1((&topo,))?;
            for key in topo.cast::<PyDict>()?.values().iter() {
                if key.is_none() {
                    unread = true;
                } else if Self::sentinel(&key)? {
                    unknown = true;
                }
            }
            rows
        };
        let groups = groups(&rows)?;
        let why = core::topology_problem(
            win,
            clear,
            snap.getattr("masks_ok")?.is_truthy()?,
            snap.getattr("tasks")?.extract()?,
            unread,
            unknown,
            core::partitions(&groups, &cpus),
        );
        if let Some(why) = why {
            return Ok(("dev", why, Some(rows), None));
        }
        let det = snap.getattr("classes")?;
        if det.is_none() || !det.getattr("ok")?.is_truthy()? {
            let reason = if det.is_none() {
                "core classes not read".into()
            } else {
                det.getattr("source")?.extract::<String>()?
            };
            return Ok(("dev", format!("{reason}: one class"), Some(rows), None));
        }
        let caps = core_caps(&groups, &det)?;
        if caps.0.is_none() {
            let why = if caps.1.is_empty() {
                "one class".to_string()
            } else {
                caps.1
            };
            return Ok(("dev", why, Some(rows), None));
        }
        Ok(("classes", String::new(), Some(rows), Some(caps)))
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    windows_host::register(m)?;
    m.add("CPU_DETECTION_ABI", 1)?;
    topology_host::register(m)?;
    m.add_class::<CpuDetection>()
}
