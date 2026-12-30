//! Bridge directly routed requests to existing asyncio services. No JSON
//! round-trip and no copies of nested message values.
mod core;
use core::{Argument, Delivery, Payload};
use pyo3::{
    prelude::*,
    types::{PyBool, PyTuple},
};

#[pyfunction]
fn world_request(
    connection: &Bound<'_, PyAny>,
    kind: &Bound<'_, PyAny>,
    msg: &Bound<'_, PyAny>,
) -> PyResult<bool> {
    // Non-text message types and malformed Unicode are ignored as before.
    let Some(route) = kind.extract::<&str>().ok().and_then(core::route) else {
        return Ok(false);
    };
    let py = connection.py();
    let result = match route.payload {
        Payload::Message => connection.call_method1(route.handler, (msg,))?,
        Payload::Fields([]) => connection.call_method0(route.handler)?,
        Payload::Fields(args) => {
            let handler = connection.getattr(route.handler)?;
            let values = args
                .iter()
                .map(|arg| match arg {
                    Argument::Value(field) => msg.call_method1("get", (*field,)),
                    Argument::Flag(field) => {
                        let v = msg.call_method1("get", (*field,))?;
                        Ok(PyBool::new(py, v.is(&PyBool::new(py, true)))
                            .to_owned()
                            .into_any())
                    }
                })
                .collect::<PyResult<Vec<_>>>()?;
            handler.call1(PyTuple::new(py, values)?)?
        }
    };
    if route.delivery == Delivery::Task {
        connection.call_method1("spawn", (result,))?;
    }
    Ok(true)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("WORLD_REQUEST_ABI", 1)?;
    m.add_function(wrap_pyfunction!(world_request, m)?)?;
    Ok(())
}
