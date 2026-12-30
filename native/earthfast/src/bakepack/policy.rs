//! The switches part of the packs' key. The host owns the keyed environment, the map versions and the refresh
//! (bakepack.sync: it waits for downloads, and no Rust frame may be on that thread then).
use pyo3::{
    prelude::*,
    types::{PyDict, PySlice},
};
type Obj<'py> = Bound<'py, PyAny>;
type Ctx<'py> = Bound<'py, PyModule>;

#[pyfunction]
pub(super) fn bp_switches<'py>(cx: &Ctx<'py>) -> PyResult<Obj<'py>> {
    let cache = cx.getattr("_switches")?;
    if !cache.is_truthy()? {
        let py = cx.py();
        let hashlib = py.import("hashlib")?;
        let revisit = py.import("revisit")?;
        let roads = py.import("roads")?;
        let local = cx.getattr("CELL_SCOPED")?;
        let neutral = revisit.getattr("PLAN_NEUTRAL")?;
        let sw = PyDict::new(py);
        for item in cx
            .getattr("os")?
            .getattr("environ")?
            .call_method0("items")?
            .try_iter()?
        {
            let pair = item?;
            let name = pair.get_item(0)?;
            if revisit.call_method1("keyed_env", (&name,))?.is_truthy()?
                && !local.contains(&name)?
                && !neutral.contains(&name)?
            {
                sw.set_item(name, pair.get_item(1)?)?;
            }
        }
        sw.set_item(
            "BNE_BRIDGE_PROFILE",
            roads.call_method0("bridge_profile_mode")?,
        )?;
        let digest = hashlib.call_method0("sha1")?;
        let keys = sw.keys();
        keys.sort()?;
        for key in keys.iter() {
            let value = revisit.call_method1("keyed_value", (&key, sw.as_any().get_item(&key)?))?;
            digest.call_method1("update", (value.call_method0("encode")?,))?;
        }
        let text = digest.call_method0("hexdigest")?;
        cx.getattr("_switches")?
            .call_method1("append", (text.get_item(PySlice::new(py, 0, 16, 1))?,))?;
    }
    cx.getattr("_switches")?.get_item(0)
}

#[pyfunction]
pub(super) fn bp_meta_init(cx: &Ctx<'_>, this: &Obj<'_>, meta: &Obj<'_>) -> PyResult<()> {
    let _ = cx;
    this.setattr("meta", meta)
}
