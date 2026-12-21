//! Launcher support, memory and error notices. Translation and console I/O
//! remain host adapters, as does textwrap for language-specific line breaks.
mod core;
use pyo3::exceptions::{PyException, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyList, PyString};
type Obj<'py> = Bound<'py, PyAny>;

fn wrap_lines<'py>(text: &Obj<'py>, width: usize, wrap: &Obj<'py>) -> PyResult<Obj<'py>> {
    if let Ok(value) = text.cast_exact::<PyString>() {
        if let Ok(plain) = value.to_str() {
            if let Some(lines) = core::plain_lines(plain, width) {
                return Ok(PyList::new(text.py(), lines)?.into_any());
            }
        }
    }
    wrap.call1((text, width))
}

#[pyfunction]
fn launch_support(
    multiplayer: &Obj<'_>,
    line1: &Obj<'_>,
    line2: &Obj<'_>,
    say: &Obj<'_>,
    out: &Obj<'_>,
) -> PyResult<()> {
    if multiplayer.is_truthy()? {
        for line in core::MULTIPLAYER {
            out.call1((line,))?;
        }
    } else {
        say.call1((line1.call0()?,))?;
        say.call1((line2.call0()?,))?;
    }
    Ok(())
}

// A supplied notice supports tuple unpacking, including other iterables.
fn fields<'py>(notice: &Obj<'py>) -> PyResult<(Obj<'py>, Obj<'py>)> {
    let mut iter = match notice.try_iter() {
        Ok(iter) => iter,
        Err(e)
            if e.is_instance_of::<PyTypeError>(notice.py()) && !notice.hasattr("__iter__")? =>
        {
            return Err(PyTypeError::new_err(format!(
                "cannot unpack non-iterable {} object",
                notice.get_type().name()?
            )));
        }
        Err(e) => return Err(e),
    };
    let mut take = |n| {
        iter.next().transpose()?.ok_or_else(|| {
            PyValueError::new_err(format!("not enough values to unpack (expected 2, got {n})"))
        })
    };
    let head = take(0)?;
    let text = take(1)?;
    if iter.next().transpose()?.is_some() {
        return Err(PyValueError::new_err(
            "too many values to unpack (expected 2)",
        ));
    }
    Ok((head, text))
}

fn write_lines<'py>(
    text: &Obj<'py>,
    width: usize,
    format: &str,
    wrap: &Obj<'py>,
    out: &Obj<'py>,
) -> PyResult<()> {
    let template = PyString::new(text.py(), format);
    for line in wrap_lines(text, width, wrap)?.try_iter()? {
        out.call1((template.call_method1("format", (line?,))?,))?;
    }
    Ok(())
}

#[pyfunction]
fn launch_memory_notice<'py>(
    given: &Obj<'py>,
    query: &Obj<'py>,
    wrap: &Obj<'py>,
    out: &Obj<'py>,
) -> PyResult<bool> {
    let py = given.py();
    let notice = if given.is_none() {
        match query.call0() {
            Ok(v) => v,
            Err(e) if e.is_instance_of::<PyException>(py) => return Ok(false),
            Err(e) => return Err(e),
        }
    } else {
        given.clone()
    };
    if !notice.is_truthy()? {
        return Ok(false);
    }
    let (head, text) = fields(&notice)?;
    out.call1(("",))?;
    out.call1((core::RULE,))?;
    let title = PyString::new(py, "  {}:").call_method1("format", (head,))?;
    out.call1((title,))?;
    write_lines(&text, 76, "  {}", wrap, out)?;
    out.call1((core::RULE,))?;
    Ok(true)
}

#[pyfunction]
fn launch_problem<'py>(
    message: &Obj<'py>,
    hint: &Obj<'py>,
    prefix: &Obj<'py>,
    wrap: &Obj<'py>,
    out: &Obj<'py>,
) -> PyResult<()> {
    let py = message.py();
    out.call1(("",))?;
    let lines = wrap_lines(message, 78, wrap)?;
    let joined = PyString::new(py, "\n           ").call_method1("join", (lines,))?;
    let title = PyString::new(py, "  ").add(prefix.call1((joined,))?)?;
    out.call1((title,))?;
    if hint.is_truthy()? {
        write_lines(hint, 78, "           {}", wrap, out)?;
    }
    out.call1(("",))?;
    Ok(())
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("LAUNCH_NOTICE_ABI", 1)?;
    m.add_function(wrap_pyfunction!(launch_support, m)?)?;
    m.add_function(wrap_pyfunction!(launch_memory_notice, m)?)?;
    m.add_function(wrap_pyfunction!(launch_problem, m)?)?;
    Ok(())
}
