//! argparse adapter. Preserve the real parser's type converters, action
//! order, dynamic defaults, refusal messages and help for both supervisors.
mod core;
mod schema;
use pyo3::{
    exceptions::PyValueError,
    prelude::*,
    types::{PyDict, PyFloat, PyInt, PyList, PyString, PyTuple},
};
use schema::{DefaultValue, Flag, Kind, OPTIONS};

fn argument_error(py: Python<'_>, message: &str) -> PyResult<PyErr> {
    Ok(PyErr::from_value(
        py.import("argparse")?
            .getattr("ArgumentTypeError")?
            .call1((message,))?,
    ))
}

fn pixel(text: &Bound<'_, PyAny>) -> PyResult<u32> {
    let py = text.py();
    // CPython handles decimal Unicode, underscores, integer digit limits
    // and the distinction between ValueError and ArgumentTypeError.
    let px = py.get_type::<PyInt>().call1((text,))?;
    match px.extract::<u32>() {
        Ok(n) if core::texture(n) => Ok(n),
        _ => Err(argument_error(
            py,
            "texture size must be a power of two from 16 to 2048",
        )?),
    }
}

#[pyclass(frozen, module = "earthfast")]
struct ServerFlags;

#[pymethods]
impl ServerFlags {
    #[staticmethod]
    fn texture(text: &Bound<'_, PyAny>) -> PyResult<u32> {
        pixel(text)
    }

    #[staticmethod]
    fn textures<'py>(text: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyTuple>> {
        let parts = text.call_method1("split", (",",))?;
        let px = parts
            .try_iter()?
            .map(|s| pixel(&s?))
            .collect::<PyResult<Vec<_>>>()?;
        PyTuple::new(text.py(), px)
    }

    #[staticmethod]
    fn radii(py: Python<'_>, exact: f64, next: f64) -> PyResult<(f64, f64)> {
        if !core::radii(exact, next) {
            return Err(argument_error(
                py,
                "need 0 <= exact-level radius <= next-level radius",
            )?);
        }
        Ok((exact, next))
    }

    #[staticmethod]
    fn cache_cap(text: &Bound<'_, PyAny>, maximum: &Bound<'_, PyAny>) -> PyResult<f64> {
        let py = text.py();
        let gb = match py.get_type::<PyFloat>().call1((text,)) {
            Ok(v) => v,
            Err(e) if e.is_instance_of::<PyValueError>(py) => {
                return Err(argument_error(py, &e.value(py).str()?.to_string())?)
            }
            Err(e) => return Err(e),
        };
        let n = gb.extract::<f64>()?;
        if !core::cache_cap(n, maximum.extract()?) {
            let limit = maximum.call_method1("__format__", ("g",))?;
            let message = format!(
                "cache cap {} GB: a number from 0 to {limit} (0 = unlimited)",
                gb.repr()?
            );
            return Err(argument_error(py, &message)?);
        }
        Ok(n)
    }

    #[staticmethod]
    fn imagery<'py>(
        text: &Bound<'py, PyAny>,
        sources: &Bound<'py, PyAny>,
        retired: &Bound<'py, PyAny>,
    ) -> PyResult<Option<Bound<'py, PyTuple>>> {
        let py = text.py();
        // Use Python text operations to preserve Unicode case folding and
        // unpaired surrogates in the error's repr exactly as argparse does.
        let normalize = |s: &Bound<'py, PyAny>| s.call_method0("strip")?.call_method0("lower");
        if normalize(text)?.eq("off")? {
            return Ok(None);
        }
        let split = text.call_method1("split", (",",))?;
        let items = split.try_iter()?.map(|s| normalize(&s?));
        match core::imagery(
            items,
            |s| Ok(!s.is_truthy()? || retired.contains(s)?),
            |s| sources.contains(s),
        )? {
            Ok(chain) => Ok(Some(PyTuple::new(py, chain)?)),
            Err(bad) => {
                let detail = if bad.is_empty() {
                    text.repr()?
                } else {
                    PyList::new(py, bad)?.repr()?
                };
                let names = PyString::new(py, ", ").call_method1("join", (sources,))?;
                Err(PyValueError::new_err(format!(
                    "unknown imagery source(s) {detail}; choose from {names} or off"
                )))
            }
        }
    }

    #[staticmethod]
    fn reports_allowed(
        telemetry: &Bound<'_, PyAny>,
        offline: &Bound<'_, PyAny>,
        env: &Bound<'_, PyAny>,
    ) -> PyResult<bool> {
        core::uploads(
            telemetry.eq("on")?,
            || offline.is_truthy(),
            || env.call_method1("get", ("CI",))?.is_truthy(),
            || {
                Ok(env
                    .call_method1("get", ("BNE_TELEMETRY", "on"))?
                    .call_method0("lower")?
                    .str()?
                    .to_string_lossy()
                    .into_owned())
            },
        )
    }

    #[staticmethod]
    fn layout_problem(
        args: &Bound<'_, PyAny>,
        spec: &Bound<'_, PyAny>,
    ) -> PyResult<Option<String>> {
        core::layout(
            spec.getattr("mesh_layout")?
                .contains(args.getattr("near_visual")?)?,
            || {
                let cells = args.getattr("cells")?;
                Ok(!cells.is_none() && cells.ne(32)?)
            },
            || {
                let block = args.getattr("block")?;
                if !block.is_none() && block.ne(spec.getattr("terrain_block")?)? {
                    Ok(Some(block.str()?.to_string()))
                } else {
                    Ok(None)
                }
            },
            || args.getattr("horizon")?.is_truthy(),
        )
    }

    #[staticmethod]
    fn configure(
        parser: &Bound<'_, PyAny>,
        spec: &Bound<'_, PyAny>,
        user_dir: &Bound<'_, PyAny>,
        cache_dir: &Bound<'_, PyAny>,
        poles: &Bound<'_, PyAny>,
        converters: &Bound<'_, PyTuple>,
    ) -> PyResult<()> {
        let py = parser.py();
        let add = parser.getattr("add_argument")?;
        let integer = py.get_type::<PyInt>();
        let number = py.get_type::<PyFloat>();
        let on_off = ("on", "off").into_pyobject(py)?;
        for &Flag(name, kind, default, help) in OPTIONS {
            let kw = PyDict::new(py);
            use Kind::*;
            match kind {
                Integer => kw.set_item("type", &integer)?,
                IntChoices(key) => {
                    kw.set_item("type", &integer)?;
                    kw.set_item("choices", spec.getattr(key)?)?;
                }
                Number | Memory => kw.set_item("type", &number)?,
                Text => {}
                Imagery => kw.set_item("type", spec.getattr("parse_chain")?)?,
                Cap => kw.set_item("type", spec.getattr("parse_cache_cap")?)?,
                Texture => kw.set_item("type", converters.get_item(0)?)?,
                TextureList => kw.set_item("type", converters.get_item(1)?)?,
                Radii => kw.set_item("type", converters.get_item(2)?)?,
                Choices(key) => kw.set_item("choices", spec.getattr(key)?)?,
                OnOff => kw.set_item("choices", &on_off)?,
                OneOf(choices) => {
                    kw.set_item("choices", PyTuple::new(py, choices.iter().copied())?)?
                }
                Boolean => kw.set_item("action", converters.get_item(3)?)?,
                Switch | Verbose => kw.set_item("action", "store_true")?,
            }
            use DefaultValue::*;
            match default {
                Omit => {}
                Unset => kw.set_item("default", py.None())?,
                Int(n) => kw.set_item("default", n)?,
                Float(n) => kw.set_item("default", n)?,
                String(s) => kw.set_item("default", s)?,
                Spec(key) => kw.set_item("default", spec.getattr(key)?)?,
                UserDir => kw.set_item("default", user_dir)?,
                CacheDir => kw.set_item("default", cache_dir)?,
                Poles => kw.set_item("default", poles)?,
                PrefetchKm => kw.set_item(
                    "default",
                    core::prefetch_km(spec.getattr("route_ahead_max_m")?.extract()?),
                )?,
            }
            if matches!(kind, Cap | Memory) {
                kw.set_item("metavar", "GB")?;
            }
            if kind == Cap {
                let gb = spec
                    .getattr("default_cap_gb")?
                    .call_method1("__format__", ("g",))?;
                kw.set_item("help", help.replace("{cap}", &gb.to_string()))?;
            } else if !help.is_empty() {
                kw.set_item("help", help)?;
            }
            if kind == Verbose {
                add.call(("-v", name), Some(&kw))?;
            } else {
                add.call((name,), Some(&kw))?;
            }
        }
        Ok(())
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("SERVER_FLAGS_ABI", 1)?;
    m.add_class::<ServerFlags>()
}
