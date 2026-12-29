//! Python callbacks keep the launcher UI, settings and platform APIs in place.
mod core;
use core::{Answer, Selection};
use pyo3::{
    exceptions::{PyEOFError, PyOSError},
    prelude::*,
    types::PyInt,
};

// Match input(), including Unicode digits and Python's integer parsing errors.
// A closed input stream cancels. Other failures are never an implicit choice.
fn answer<'py>(
    py: Python<'py>,
    read: PyResult<Bound<'py, PyAny>>,
) -> PyResult<Option<Bound<'py, PyAny>>> {
    let v = match read {
        Ok(v) if v.is_truthy()? => v,
        Ok(_) => return Ok(Some(pyo3::types::PyString::new(py, "").into_any())),
        Err(e) if e.is_instance_of::<PyEOFError>(py) || e.is_instance_of::<PyOSError>(py) => {
            return Ok(None)
        }
        Err(e) => return Err(e),
    };
    Ok(Some(v.call_method0("strip")?.call_method0("lower")?))
}

#[pyfunction]
fn launch_menu<'py>(
    installs: &Bound<'py, PyAny>,
    read: &Bound<'py, PyAny>,
    save: &Bound<'py, PyAny>,
    folder: &Bound<'py, PyAny>,
    retry: &Bound<'py, PyAny>,
) -> PyResult<Option<Bound<'py, PyAny>>> {
    let py = installs.py();
    core::menu(
        installs.len()?,
        |span| {
            let Some(a) = answer(py, read.call1((span,)))? else {
                return Ok(Answer::Closed);
            };
            if a.eq("m")? {
                return Ok(Answer::Manual);
            }
            if a.call_method0("isdigit")?.is_truthy()? {
                let n = py.get_type::<PyInt>().call1((a,))?;
                if let Ok(index) = n.extract::<usize>() {
                    return Ok(Answer::Number(index));
                }
            }
            Ok(Answer::Invalid)
        },
        |i| {
            let root = installs.get_item(i)?.getattr("root")?;
            Ok(save.call1((&root,))?.is_truthy()?.then_some(root))
        },
        || Ok(Some(folder.call0()?)),
        || retry.call0().map(|_| ()),
    )
}

#[pyfunction]
fn launch_mode_prompt(
    store: &str,
    read: &Bound<'_, PyAny>,
    save: &Bound<'_, PyAny>,
) -> PyResult<()> {
    if core::steam_copy(store) {
        if let Some(a) = answer(read.py(), read.call0())? {
            let input = a.cast::<pyo3::types::PyString>()?.to_string_lossy();
            save.call1((core::mode(&input),))?;
        }
    }
    Ok(())
}

#[pyfunction]
fn launch_select<'py>(
    py: Python<'py>,
    windows: bool,
    proton: bool,
    gamescope: bool,
    can_ask: bool,
    explicit: bool,
    has_mode: bool,
    find: &Bound<'py, PyAny>,
    menu: &Bound<'py, PyAny>,
    folder: &Bound<'py, PyAny>,
    mode: &Bound<'py, PyAny>,
    notice: &Bound<'py, PyAny>,
) -> PyResult<(Option<Bound<'py, PyAny>>, &'static str)> {
    let plan = core::Plan::new(windows, proton, gamescope, can_ask, explicit);
    if !plan.discover() {
        return Ok((None, plan.build));
    }
    let copies = find.call0()?;
    let count = copies.len()?;
    let mut first = if count > 0 {
        Some(copies.get_item(0)?)
    } else {
        None
    };
    let saved = match first.as_ref() {
        Some(v) => v.getattr("source")?.eq("saved")?,
        None => false,
    };
    let decision = plan.selection(count, saved);
    let refresh = match decision {
        Selection::First => false,
        Selection::FirstWithNotice => {
            notice.call1((copies.get_item(0)?, count))?;
            false
        }
        Selection::Menu => {
            let chosen = menu.call1((&copies,))?.is_truthy()?;
            if !chosen {
                if let Some(pick) = &first {
                    notice.call1((pick, py.None()))?;
                }
            }
            chosen
        }
        Selection::Folder => folder.call0()?.is_truthy()?,
    };
    if refresh {
        // Never trust a stale menu entry. Re-read discovery after the settings
        // writer accepted the choice, even when a game folder has disappeared.
        let updated = find.call0()?;
        first = if updated.is_truthy()? {
            Some(updated.get_item(0)?)
        } else {
            None
        };
        if decision == Selection::Menu && !has_mode {
            if let Some(pick) = &first {
                mode.call1((pick,))?;
            }
        }
    }
    Ok((first, plan.build))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("LAUNCH_CHOICE_ABI", 1)?;
    m.add_function(wrap_pyfunction!(launch_menu, m)?)?;
    m.add_function(wrap_pyfunction!(launch_mode_prompt, m)?)?;
    m.add_function(wrap_pyfunction!(launch_select, m)?)?;
    Ok(())
}
