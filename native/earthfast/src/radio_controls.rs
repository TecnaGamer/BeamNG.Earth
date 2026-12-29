//! Map radio messages to native controls, command decisions and synth
//! snapshots. Keep event-loop I/O in radio.py.
mod core;
use core::{prefix, Action, Catalogue, Command};
use pyo3::{
    intern,
    prelude::*,
    types::{PyBool, PyDict, PyFloat, PyInt, PyList, PySet, PyString, PyTuple},
};

type Obj<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Set<'py> = Bound<'py, PySet>;
type Tuple<'py> = Bound<'py, PyTuple>;
fn field<'py>(py: Python<'py>, s: &str) -> Bound<'py, PyString> {
    macro_rules! keys {
        ($($key:literal),+) => {
            match s { $($key=>intern!(py,$key).clone(),)+ _=>PyString::new(py,s) }
        }
    }
    keys!(
        "seq", "power", "inVeh", "ign", "music", "vol", "ducks", "quiet", "tunnel", "flash", "t0",
        "depth", "id", "arg", "cmd", "band", "slots", "rt", "key", "st", "slot", "reason", "urls",
        "name"
    )
}
fn get<'py>(d: &Dict<'py>, key: &str) -> PyResult<Obj<'py>> {
    Ok(d.get_item(field(d.py(), key))?
        .unwrap_or_else(|| d.py().None().into_bound(d.py())))
}
fn yes(v: &Obj<'_>) -> bool {
    v.is(&PyBool::new(v.py(), true))
}
fn numeric(v: &Obj<'_>) -> bool {
    v.is_exact_instance_of::<PyInt>() || v.is_exact_instance_of::<PyFloat>()
}
fn bounded<'py>(v: Obj<'py>, lo: i32, hi: i32) -> PyResult<Obj<'py>> {
    let py = v.py();
    let n = if !numeric(&v) {
        1
    } else if v.lt(lo)? {
        lo
    } else if v.gt(hi)? {
        hi
    } else if v.ge(lo)? {
        return Ok(v);
    } else {
        1
    };
    Ok(n.into_pyobject(py)?.into_any())
}
fn id(d: &Dict<'_>, key: &str, previous: i64) -> PyResult<Option<i64>> {
    Ok(d.get_item(field(d.py(), key))?
        .filter(|v| v.is_exact_instance_of::<PyInt>())
        .and_then(|v| v.extract::<i64>().ok())
        .filter(|id| core::id_valid(*id, previous)))
}
fn string<'a>(v: &'a Obj<'_>) -> &'a str {
    v.extract::<&str>().unwrap_or("")
}

#[pyclass(frozen, module = "earthfast")]
struct RadioControls {
    official: Vec<String>,
    optional: Vec<String>,
    bands: Vec<String>,
}

#[pymethods]
impl RadioControls {
    #[new]
    fn new(official: Vec<String>, optional: Vec<String>, bands: Vec<String>) -> Self {
        Self {
            official,
            optional,
            bands,
        }
    }

    fn setup<'py>(&self, msg: &Dict<'py>) -> PyResult<(Tuple<'py>, &'static str)> {
        let options = get(msg, "sources")?;
        let options = options.cast::<PyDict>().ok();
        let mut enabled = Vec::new();
        for (list, default) in [(&self.official, true), (&self.optional, false)] {
            for name in list {
                let opt = options.map(|d| d.get_item(name)).transpose()?.flatten();
                if opt.as_ref().map_or(default, yes) {
                    enabled.push(name);
                }
            }
        }
        let realism = if string(&get(msg, "realism")?) == "clean" {
            "clean"
        } else {
            "real"
        };
        Ok((PyTuple::new(msg.py(), enabled)?, realism))
    }

    fn restore<'py>(
        &self,
        band: &Obj<'py>,
        freq: &Obj<'py>,
    ) -> PyResult<Option<(Obj<'py>, Option<Obj<'py>>)>> {
        if !self.bands.iter().any(|v| v == string(band)) {
            return Ok(None);
        }
        let tune = numeric(freq) && freq.gt(0)? && freq.le(1710)?;
        Ok(Some((band.clone(), tune.then(|| freq.clone()))))
    }

    fn control<'py>(&self, msg: &Dict<'py>, previous: i64) -> PyResult<Option<(i64, Dict<'py>)>> {
        let Some(seq) = id(msg, "seq", previous)? else {
            return Ok(None);
        };
        let py = msg.py();
        let ctl = PyDict::new(py);
        for key in ["inVeh", "power", "quiet", "tunnel"] {
            ctl.set_item(field(py, key), yes(&get(msg, key)?))?;
        }
        ctl.set_item(
            intern!(ctl.py(), "ign"),
            core::ignition(string(&get(msg, "ign")?)),
        )?;
        ctl.set_item(
            intern!(ctl.py(), "music"),
            bounded(get(msg, "music")?, 0, 1)?,
        )?;
        ctl.set_item(intern!(ctl.py(), "vol"), bounded(get(msg, "vol")?, 0, 2)?)?;
        let ducks = PyList::empty(py);
        if let Ok(rows) = get(msg, "ducks")?.cast::<PyList>() {
            'row: for row in rows.iter().take(core::DUCKS) {
                let Ok(d) = row.cast::<PyDict>() else {
                    continue;
                };
                let clean = PyDict::new(py);
                for key in ["flash", "t0", "depth"] {
                    let v = get(d, key)?;
                    if !numeric(&v) || !v.extract::<f64>().is_ok_and(core::duck_value) {
                        continue 'row;
                    }
                    clean.set_item(field(py, key), v)?;
                }
                ducks.append(clean)?;
            }
        }
        ctl.set_item(intern!(ctl.py(), "ducks"), ducks)?;
        Ok(Some((seq, ctl)))
    }

    fn command<'py>(
        &self,
        msg: &Dict<'py>,
        previous: i64,
        count: usize,
    ) -> PyResult<Option<(i64, Obj<'py>, Obj<'py>)>> {
        let Some(n) = id(msg, "id", previous)? else {
            return Ok(None);
        };
        let cmd = get(msg, "cmd")?;
        if count >= core::COMMANDS || Command::parse(string(&cmd)).is_none() {
            return Ok(None);
        }
        Ok(Some((n, cmd, bounded(get(msg, "arg")?, -10000, 10000)?)))
    }

    fn list_request<'py>(&self, msg: &Dict<'py>) -> PyResult<Option<(i64, Obj<'py>)>> {
        let Some(n) = id(msg, "id", -1)? else {
            return Ok(None);
        };
        let band = get(msg, "band")?;
        Ok(self
            .bands
            .iter()
            .any(|v| v == string(&band))
            .then_some((n, band)))
    }

    fn next_command(
        &self,
        commands: &List<'_>,
        ready_since: Option<f64>,
        failed: bool,
        now: f64,
        pose: bool,
    ) -> PyResult<Option<(usize, bool, bool)>> {
        let catalogue = Catalogue {
            ready_since,
            failed,
            now,
        };
        for (i, item) in commands.iter().enumerate() {
            let cmd = item.get_item(1)?;
            let Some(command) = Command::parse(string(&cmd)) else {
                continue;
            };
            let action = catalogue.action(command, item.get_item(3)?.extract()?, pose);
            if action != Action::Wait {
                return Ok(Some((
                    i,
                    action == Action::Unavailable,
                    action == Action::UpdateThenRun,
                )));
            }
        }
        Ok(None)
    }
    fn powered(&self, ctl: &Dict<'_>, live: bool) -> PyResult<bool> {
        if !live {
            return Ok(false);
        }
        Ok(core::powered(
            live,
            yes(&get(ctl, "power")?),
            yes(&get(ctl, "inVeh")?),
            string(&get(ctl, "ign")?),
        ))
    }

    fn voices<'py>(
        &self,
        state: &Dict<'py>,
        snapshot: &Dict<'py>,
        powered: bool,
        available: &Obj<'py>,
    ) -> PyResult<List<'py>> {
        let py = state.py();
        let out = PyList::empty(py);
        if powered {
            let key = intern!(py, "key");
            let urls = intern!(py, "urls");
            for voice in snapshot.as_any().get_item("voices")?.try_iter()? {
                let voice = voice?;
                let station = voice.get_item(key)?;
                let choices = available.call1((&station, voice.get_item(urls)?))?;
                voice.set_item(urls, &choices)?;
                if choices.is_truthy()? {
                    out.append(voice)?;
                } else if station.eq(get(state, "key")?)? {
                    state.set_item("audio", "failed")?;
                }
            }
        }
        Ok(out)
    }

    fn display<'py>(
        &self,
        state: &Dict<'py>,
        reply: &Dict<'py>,
        reason: &Obj<'py>,
        capable: bool,
        ready: bool,
    ) -> PyResult<Dict<'py>> {
        let display = state.copy()?;
        for (key, value) in reply.iter() {
            display.set_item(key, value)?;
        }
        let failed = reason.is_truthy()?;
        display.set_item(
            intern!(display.py(), "status"),
            core::status(failed, capable, ready),
        )?;
        display.set_item(intern!(display.py(), "on"), true)?;
        if failed {
            display.set_item(intern!(display.py(), "reason"), reason)?;
        }
        Ok(display)
    }

    fn snapshot(
        &self,
        snapshot: &Dict<'_>,
        powered: bool,
        ctl: &Dict<'_>,
        voices: &List<'_>,
    ) -> PyResult<()> {
        snapshot.set_item(intern!(snapshot.py(), "on"), powered)?;
        for key in ["quiet", "music"] {
            snapshot.set_item(field(snapshot.py(), key), get(ctl, key)?)?;
        }
        snapshot.set_item(intern!(snapshot.py(), "voices"), voices)?;
        for key in ["vol", "ducks"] {
            snapshot.set_item(field(snapshot.py(), key), get(ctl, key)?)?;
        }
        let tone = PyDict::new(snapshot.py());
        tone.set_item(intern!(tone.py(), "bass"), 0)?;
        tone.set_item(intern!(tone.py(), "treble"), 0)?;
        snapshot.set_item(intern!(snapshot.py(), "tone"), tone)
    }

    fn synth_status<'py>(
        &self,
        report: &Obj<'py>,
        sent: &Obj<'py>,
        reported: &Set<'py>,
    ) -> PyResult<(List<'py>, Set<'py>, List<'py>)> {
        let py = report.py();
        let rows = PyList::empty(py);
        let failures = PySet::empty(py)?;
        let actions = PyList::empty(py);
        let Ok(d) = report.cast::<PyDict>() else {
            return Ok((rows, failures, actions));
        };
        let slots = get(d, "slots")?;
        let Ok(slots) = slots.cast::<PyList>() else {
            return Ok((rows, failures, actions));
        };
        let titles = get(d, "rt")?;
        for slot in slots.iter().take(core::SLOTS) {
            let Ok(item) = slot.cast::<PyDict>() else {
                continue;
            };
            let key = get(item, "key")?;
            let state = get(item, "st")?;
            if !key.is_instance_of::<PyString>()
                || key.len()? > 64
                || !state.is_instance_of::<PyString>()
            {
                continue;
            }
            let title = titles
                .cast::<PyDict>()
                .ok()
                .map(|d| d.get_item(&key))
                .transpose()?
                .flatten();
            let text = title.as_ref().map(string).unwrap_or("");
            rows.append((&key, prefix(string(&state), 16), prefix(text, 512)))?;
            if string(&state) != "failed" {
                continue;
            }
            let reason = get(item, "reason")?;
            let index = get(item, "slot")?;
            if !reason.is_instance_of::<PyString>() || !index.is_exact_instance_of::<PyInt>() {
                continue;
            }
            let failure = (&key, &index, prefix(string(&reason), 32)).into_pyobject(py)?;
            failures.add(&failure)?;
            if reported.contains(&failure)? || sent.is_none() {
                continue;
            }
            for voice in sent.try_iter()? {
                let voice = voice?;
                if voice.get_item("slot")?.eq(&index)? && voice.get_item("key")?.eq(&key)? {
                    let urls = voice.get_item("urls")?;
                    // Multiple URLs can rotate on retries. Never penalize an
                    // address unless the failed voice unambiguously names it.
                    if urls.len()? == 1 {
                        actions.append((
                            &key,
                            urls.get_item(0)?,
                            &reason,
                            get(item, "retryAfter")?,
                        ))?;
                    }
                    break;
                }
            }
        }
        Ok((rows, failures, actions))
    }
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("RADIO_CONTROLS_ABI", 1)?;
    m.add_class::<RadioControls>()
}
