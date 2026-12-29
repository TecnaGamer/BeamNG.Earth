//! Temporary kernel32 callback adapter. Ordinary Toolhelp exceptions end a
//! partial walk. Process and thread CloseHandle exceptions still propagate.
use super::{
    cpu_sets::{self, Step},
    Obj,
};
use pyo3::{exceptions::PyException, prelude::*};

#[pyclass(frozen, module = "earthfast")]
struct WindowsCpuSets;

#[pymethods]
impl WindowsCpuSets {
    #[staticmethod]
    fn threads(pid: &Obj<'_>, snapshot: &Obj<'_>) -> PyResult<(Vec<u32>, bool)> {
        let handle = match snapshot.call0() {
            Ok(v) if v.is_none() => return Ok((vec![], false)),
            Ok(v) => v,
            Err(e) if e.is_instance_of::<PyException>(snapshot.py()) => return Ok((vec![], false)),
            Err(e) => return Err(e),
        };
        let (next, close): (Obj<'_>, Obj<'_>) = handle.extract()?;
        // A PID outside DWORD range cannot equal a reported owner.
        let result = cpu_sets::threads(pid.extract().ok(), |first| {
            let value = match next.call1((first,)) {
                Ok(v) => v,
                Err(e) if e.is_instance_of::<PyException>(next.py()) => return Ok(Step::End(None)),
                Err(e) => return Err(e),
            };
            if value.is_none() || value.is_instance_of::<pyo3::types::PyInt>() {
                return Ok(Step::End(value.extract()?));
            }
            let (size, thread, owner) = value.extract()?;
            Ok(Step::Entry {
                size,
                thread,
                owner,
            })
        });
        match close.call0() {
            Ok(_) => result,
            Err(e) if e.is_instance_of::<PyException>(close.py()) => {
                result.map(|(ids, _)| (ids, false))
            }
            Err(e) => Err(e),
        }
    }

    #[staticmethod]
    fn clear(
        process: &Obj<'_>,
        pid: &Obj<'_>,
        list: &Obj<'_>,
        query: Option<&Obj<'_>>,
    ) -> PyResult<Option<bool>> {
        cpu_sets::clear(
            process.call0()?.extract()?,
            || list.call1((pid,))?.extract(),
            query.map(|f| move |id: u32| f.call1((id,))?.extract()),
        )
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("WINDOWS_CPU_SETS_ABI", 1)?;
    m.add_class::<WindowsCpuSets>()
}
