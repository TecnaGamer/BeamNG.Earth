//! A plan is a single zlib stream. The decoder gets one byte beyond the
//! item limit so that a stream ending exactly at that limit can finish.
use pyo3::{
    exceptions::{PyMemoryError, PyOverflowError, PyValueError},
    intern,
    prelude::*,
    types::PyBytes,
};
use zlib_rs::{Inflate, InflateError, InflateFlush, Status};

#[derive(Debug)]
enum Failure {
    Limit,
    Allocate,
    Stream(InflateError, Option<&'static str>),
}

// The fast decoder in zlib-rs 0.6.8 can overwrite a bad data
// diagnostic before returning. On that error only, recover the first
// diagnostic with a small output window. Never accept data on this pass.
#[cold]
fn stream_error(reader: &mut Inflate, input: &[u8], limit: usize, e: InflateError) -> Failure {
    let reason = reader.error_message();
    if reason == Some("repeated call with bad state") {
        reader.reset(true);
        let mut scratch = [0; 256];
        while reader.total_out() < limit as u64 {
            let pos = reader.total_in() as usize;
            let used = reader.total_out() as usize;
            let n = scratch.len().min(limit - used);
            match reader.decompress(&input[pos..], &mut scratch[..n], InflateFlush::NoFlush) {
                Err(cause) => return Failure::Stream(cause, reader.error_message()),
                Ok(Status::StreamEnd) => break,
                Ok(_)
                    if pos == reader.total_in() as usize && used == reader.total_out() as usize =>
                {
                    break
                }
                _ => {}
            }
        }
    }
    Failure::Stream(e, reason)
}

fn decode(input: &[u8], limit: usize) -> Result<Vec<u8>, Failure> {
    let mut reader = Inflate::new(true, 15);
    let mut out = Vec::new();
    let mut size = limit.min(16 * 1024);
    loop {
        let used = reader.total_out() as usize;
        let pos = reader.total_in() as usize;
        if size > out.len() {
            out.try_reserve_exact(size - out.len())
                .map_err(|_| Failure::Allocate)?;
            out.resize(size, 0);
        }
        let state = reader
            .decompress(&input[pos..], &mut out[used..], InflateFlush::NoFlush)
            .map_err(|e| stream_error(&mut reader, input, limit, e))?;
        let end = reader.total_out() as usize;
        if end >= limit {
            return Err(Failure::Limit);
        }
        if state == Status::StreamEnd {
            out.truncate(end);
            return Ok(out);
        }
        if end == used && pos == reader.total_in() as usize {
            return Err(Failure::Limit);
        }
        if end == size {
            size = limit.min(size.saturating_mul(2));
        }
    }
}
fn limit_error() -> PyErr {
    PyValueError::new_err("over the cap or truncated")
}

#[pyfunction]
pub(super) fn mw_inflate<'py>(
    cx: &Bound<'py, PyModule>,
    data: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyBytes>> {
    let py = cx.py();
    let cap = intern!(py, "ITEM_MAX");
    let length = cx.getattr(cap)?.add(1)?;
    let owned;
    let raw = if let Ok(raw) = data.cast::<PyBytes>() {
        raw
    } else {
        // A contiguous buffer is required. Preserve the original buffer
        // protocol errors, including non-contiguous memoryviews.
        let stream = py.import(intern!(py, "io"))?.call_method0("BytesIO")?;
        stream.call_method1("write", (data,))?;
        owned = stream.call_method0("getvalue")?;
        owned.cast::<PyBytes>()?
    };
    let n = length.extract::<isize>().map_err(|e| {
        if e.is_instance_of::<PyOverflowError>(py) {
            PyOverflowError::new_err("Python int too large to convert to C ssize_t")
        } else {
            e
        }
    })?;
    if n < 0 {
        return Err(PyValueError::new_err("max_length must be non-negative"));
    }
    // max_length zero is the zlib API's unbounded sentinel. Even a
    // negative test setting must not allocate beyond the protocol cap.
    let bound = if n == 0 { (8 << 20) + 1 } else { n as usize };
    let bytes = raw.as_bytes();
    let result = py.detach(|| decode(bytes, bound));
    match result {
        Ok(v) if cx.getattr(cap)?.ge(v.len())? => Ok(PyBytes::new(py, &v)),
        Ok(_) | Err(Failure::Limit) => Err(limit_error()),
        Err(Failure::Allocate) => Err(PyMemoryError::new_err("while decompressing data")),
        Err(Failure::Stream(e, reason)) => {
            let code = zlib_rs::ReturnCode::from(e) as i32;
            let mut text = format!("Error {code} while decompressing data");
            if let Some(msg) = reason {
                text.push_str(": ");
                text.push_str(msg);
            }
            let err = py
                .import(intern!(py, "zlib"))?
                .getattr("error")?
                .call1((text,))?;
            Err(PyErr::from_value(err))
        }
    }
}
