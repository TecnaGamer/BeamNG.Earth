//! BeamMP's player and Lua plugin exchange padded Base64 with '-' at index 25.
//! Encoding with the wire alphabet avoids replacing and copying a whole chunk.
use base64::{
    alphabet::{Alphabet, STANDARD},
    engine::general_purpose::{GeneralPurpose, GeneralPurposeConfig},
    Engine,
};
use pyo3::{
    exceptions::{PyTypeError, PyUnicodeEncodeError, PyValueError},
    intern,
    prelude::*,
    types::{PyBytes, PyString},
};

const WIRE: Alphabet =
    match Alphabet::new("ABCDEFGHIJKLMNOPQRSTUVWXY-abcdefghijklmnopqrstuvwxyz0123456789+/") {
        Ok(value) => value,
        Err(_) => panic!("invalid BeamMP wire alphabet"),
    };
// Like strict binascii, require the padding but ignore its unused low bits.
const CONFIG: GeneralPurposeConfig =
    GeneralPurposeConfig::new().with_decode_allow_trailing_bits(true);
const PLUGIN: GeneralPurpose = GeneralPurpose::new(&WIRE, CONFIG);
const HOST: GeneralPurpose = GeneralPurpose::new(&STANDARD, CONFIG);

fn as_bytes<'py>(value: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyBytes>> {
    if let Ok(raw) = value.cast::<PyBytes>() {
        return Ok(raw.clone());
    }
    // Other buffer providers must support a simple contiguous read. BytesIO
    // uses the same buffer request and reports the provider's original error.
    let io = value.py().import("io")?.call_method0("BytesIO")?;
    io.call_method1("write", (value,))?;
    Ok(io.call_method0("getvalue")?.cast_into::<PyBytes>()?)
}

#[pyfunction]
pub(super) fn mw_b64e<'py>(
    cx: &Bound<'py, PyModule>,
    data: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyString>> {
    let bytes = as_bytes(data)?;
    Ok(PyString::new(cx.py(), &PLUGIN.encode(bytes.as_bytes())))
}

// Reproduce the host's invalid-input diagnostics only on rejected frames.
// An invalid symbol after a full padded quartet is excess data, whereas an
// ordinary symbol after an incomplete run of padding is discontinuous.
fn reason(input: &[u8], wire: bool) -> String {
    let mut data = 0usize;
    let mut pads = 0usize;
    for (i, &c) in input.iter().enumerate() {
        if c == b'=' {
            let pos = data % 4;
            if pos == 0 {
                return (if data == 0 {
                    "Leading padding not allowed"
                } else {
                    "Excess padding not allowed"
                })
                .into();
            }
            pads += 1;
            if pos >= 2 && pos + pads == 4 && i + 1 < input.len() {
                return "Excess data after padding".into();
            }
        } else if !(c.is_ascii_alphanumeric() || matches!(c, b'+' | b'/') || (wire && c == b'-')) {
            return "Only base64 data is allowed".into();
        } else if pads > 0 {
            return "Discontinuous padding not allowed".into();
        } else {
            data += 1;
        }
    }
    if data % 4 == 1 {
        format!("Invalid base64-encoded string: number of data characters ({data}) cannot be 1 more than a multiple of 4")
    } else {
        "Incorrect padding".into()
    }
}

fn decode<'py>(py: Python<'py>, input: &[u8], wire: bool) -> PyResult<Bound<'py, PyBytes>> {
    let alphabet = if wire { &PLUGIN } else { &HOST };
    let length = input.len() / 4 * 3;
    let padding = usize::from(input.ends_with(b"=")) + usize::from(input.ends_with(b"=="));
    PyBytes::new_with(py, length.saturating_sub(padding), |out| {
        if input.len() % 4 == 0 && alphabet.decode_slice(input, out).ok() == Some(out.len()) {
            return Ok(());
        }
        if wire {
            if input.contains(&b'Z') {
                return Err(PyValueError::new_err("not our base64"));
            }
            if !input.is_ascii() {
                return Err(PyValueError::new_err(
                    "string argument should contain only ASCII characters",
                ));
            }
        }
        let error = py.import(intern!(py, "binascii"))?.getattr("Error")?;
        Err(PyErr::from_value(error.call1((reason(input, wire),))?))
    })
}

#[pyfunction]
pub(super) fn mw_b64d<'py>(
    cx: &Bound<'py, PyModule>,
    text: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyBytes>> {
    let py = cx.py();
    if let Ok(s) = text.cast_exact::<PyString>() {
        if let Ok(value) = s.to_str() {
            return decode(py, value.as_bytes(), true);
        }
    }
    // String subclasses can intercept containment and replacement, and
    // surrogate-containing strings cannot be borrowed as UTF-8.
    if !text.is_instance(&py.get_type::<PyString>())? || text.contains("Z")? {
        return Err(PyValueError::new_err("not our base64"));
    }
    let value = text.call_method1("replace", ("-", "Z"))?;
    let raw = if value.is_instance(&py.get_type::<PyString>())? {
        match value.call_method1("encode", ("ascii",)) {
            Err(e) if e.is_instance_of::<PyUnicodeEncodeError>(py) => {
                return Err(PyValueError::new_err(
                    "string argument should contain only ASCII characters",
                ))
            }
            result => result?,
        }
    } else {
        // A custom replacement can yield an arbitrary buffer object.
        let view = py.import("builtins")?.getattr("memoryview")?;
        match view
            .call1((&value,))
            .and_then(|v| v.call_method0("tobytes"))
        {
            Err(e) if e.is_instance_of::<PyTypeError>(py) => {
                let name = value.getattr("__class__")?.getattr("__name__")?.repr()?;
                return Err(PyTypeError::new_err(format!(
                    "argument should be a bytes-like object or ASCII string, not {}",
                    name.to_str()?
                )));
            }
            result => result?,
        }
    };
    decode(py, as_bytes(&raw)?.as_bytes(), false)
}
