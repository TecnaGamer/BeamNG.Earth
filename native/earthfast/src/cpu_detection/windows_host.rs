//! The host supplies kernel32 calls. Only the observed sizes, status codes,
//! buffers and masks cross into the Windows discovery policy.
use super::{core, windows, Obj, Rows};
use pyo3::{
    exceptions::{PyException, PyIndexError},
    prelude::*,
    types::PyFrozenSet,
};

fn count(read: &Obj<'_>) -> PyResult<usize> {
    Ok(read.call0()?.extract::<Option<usize>>()?.unwrap_or(0))
}

fn on_query_error<T: Default>(py: Python<'_>, result: PyResult<T>) -> PyResult<T> {
    match result {
        Err(e) if e.is_instance_of::<PyException>(py) => Ok(T::default()),
        other => other,
    }
}

#[pyclass(frozen, module = "earthfast")]
struct WindowsCpu;
#[pymethods]
impl WindowsCpu {
    #[staticmethod]
    fn whole(ptr: usize, ncpu: usize) -> bool {
        windows::whole(ptr, ncpu)
    }
    #[staticmethod]
    fn bits(mask: &Obj<'_>) -> PyResult<Vec<core::Id>> {
        let low = mask.call_method1("__and__", (u64::MAX,))?.extract()?;
        Ok(core::bits(low).collect())
    }
    #[staticmethod]
    fn classes(
        ptr: usize,
        query: &Obj<'_>,
        cpu_count: &Obj<'_>,
    ) -> PyResult<Option<Vec<core::Record>>> {
        windows::classes(
            ptr,
            query.call0()?.extract()?,
            || count(cpu_count),
            |n| query.call1((n,))?.extract(),
        )
    }
    #[staticmethod]
    fn masks(query: &Obj<'_>, verdict: &Obj<'_>) -> PyResult<Vec<u64>> {
        if !verdict.is_none() {
            verdict.set_item("ok", false)?;
        }
        let (ptr, stride, size, error, fill): (usize, usize, usize, Option<u32>, Obj<'_>) =
            query.call0()?.extract()?;
        if size == 0 {
            return Ok(vec![]);
        }
        let mut reported = None;
        let (masks, complete) = windows::legacy(ptr, stride, (size, error), |n| {
            let data = fill.call1((n,))?;
            let response = data.extract::<Option<(usize, Vec<u8>)>>()?;
            reported = response.as_ref().map(|(written, _)| *written);
            Ok::<_, PyErr>(response)
        })?;
        if reported.is_some() && !verdict.is_none() {
            verdict.set_item("ok", complete)?;
        }
        // ctypes raises when a successful fill claims a record beyond
        // the spare slot. Never publish a silently truncated mask list.
        if reported.is_some_and(|n| n / stride > size / stride + 1) {
            return Err(PyIndexError::new_err("invalid index"));
        }
        Ok(masks)
    }
    #[staticmethod]
    fn cores(usable: &Obj<'_>, read_mask: &Obj<'_>, read_cores: &Obj<'_>) -> PyResult<Rows> {
        on_query_error(
            usable.py(),
            (|| {
                let mask = if usable.is_none() {
                    read_mask.call0()?.extract::<Option<u64>>()?
                } else {
                    None
                };
                let masks = read_cores.call0()?.extract::<Vec<u64>>()?;
                let filter = if usable.is_none() {
                    mask.map(|v| core::bits(v).collect())
                } else {
                    Some(super::ids(usable)?)
                };
                Ok(super::from_masks(&masks, filter.as_ref()))
            })(),
        )
    }
    #[staticmethod]
    fn own<'py>(
        ptr: usize,
        read: &Obj<'py>,
        cpu_count: &Obj<'py>,
    ) -> PyResult<Option<Bound<'py, PyFrozenSet>>> {
        on_query_error(
            read.py(),
            (|| {
                let Some(mask) = read.call0()?.extract::<Option<u64>>()? else {
                    return Ok(None);
                };
                if mask == 0 || !windows::whole(ptr, count(cpu_count)?) {
                    return Ok(None);
                }
                PyFrozenSet::new(read.py(), core::bits(mask).collect::<Vec<_>>()).map(Some)
            })(),
        )
    }
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("WINDOWS_CPU_ABI", 1)?;
    m.add_class::<WindowsCpu>()
}
