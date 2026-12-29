//! Read GeographicLib's potential and geoid correction in stream order.
//! Keep the original file-like read contract, including negative lengths
//! on malformed inputs. Never allocate from an untrusted count here.
use pyo3::{prelude::*, types::PyDict};

fn block_sizes(n: i32, m: i32) -> (i128, i128) {
    // Signed i32 headers can request more bytes than fit in a u64.
    // Each eight-byte coefficient multiplies a triangular count by 8/2.
    let (n, m) = (i128::from(n), i128::from(m));
    (4 * (m + 1) * (2 * n - m + 2), 4 * m * (2 * n - m + 1))
}

#[pyfunction]
pub fn gravity_read_cof<'py>(
    fileobj: &Bound<'py, PyAny>,
    column: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = fileobj.py();
    let read = |count: i128| fileobj.call_method1("read", (count,));
    let ident = read(8)?;
    let block = || -> PyResult<_> {
        // CPython's native buffer unpacker preserves struct.error and
        // non-contiguous buffer errors for arbitrary file-like objects.
        let header = read(8)?;
        let (n, m): (i32, i32) = py
            .import("_struct")?
            .call_method1("unpack", ("<ii", header))?
            .extract()?;
        let (nc, ns) = block_sizes(n, m);
        let buffer = py.import("numpy")?.getattr("frombuffer")?;
        // Both zero-copy views must be constructed before the first gather.
        let cf = buffer.call1((read(nc)?, "<f8"))?;
        let sf = buffer.call1((read(ns)?, "<f8"))?;
        let c = column.call1((cf, n, m, false))?;
        let s = column.call1((sf, n, m, true))?;
        Ok((n, c, s))
    };
    let (n, c, s) = block()?;
    let (corr_n, corr_c, corr_s) = block()?;
    let out = PyDict::new(py);
    // Decode last. Errors from either block precede an invalid identifier.
    out.set_item("id", ident.call_method1("decode", ("ascii",))?)?;
    out.set_item("nmax", n)?;
    out.set_item("c", c)?;
    out.set_item("s", s)?;
    out.set_item("corr_nmax", corr_n)?;
    out.set_item("corr_c", corr_c)?;
    out.set_item("corr_s", corr_s)?;
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn signed_lengths() {
        assert_eq!(block_sizes(3, 2), (72, 40));
        assert_eq!(block_sizes(-1, -1), (0, 0));
        assert_eq!(block_sizes(2190, 2159), (2400840 * 8, (2400840 - 2191) * 8));
        assert!(block_sizes(i32::MIN, i32::MAX).0 < -i128::from(u64::MAX));
    }
}
