//! Shape links are made alongside each tile build. An unpublished slot belongs to the
//! build result (including while a swap holds it); a published one belongs to the lease.
use pyo3::exceptions::PyOSError;
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use std::collections::BTreeMap;
use std::path::PathBuf;
use std::sync::{Arc, Mutex};

use super::matslots::MatSlots;
type Obj<'py> = Bound<'py, PyAny>;

#[pyclass(module = "earthfast")]
pub(super) struct PreparedShapes {
    files: BTreeMap<String, Vec<usize>>,
    serials: BTreeMap<usize, u64>,
    returned: Arc<Mutex<Vec<usize>>>,
}

impl Drop for PreparedShapes {
    fn drop(&mut self) {
        // A cancelled build or a superseded tracker can disappear on any thread. No GIL,
        // server callback or lease mutation in Drop. take() rechecks all recycled numbers.
        let mut returned = self.returned.lock().unwrap();
        for nums in self.files.values_mut() {
            returned.append(nums);
        }
    }
}

impl PreparedShapes {
    fn new(pool: &MatSlots) -> Self {
        Self {
            files: BTreeMap::new(),
            serials: BTreeMap::new(),
            returned: pool.returned.clone(),
        }
    }

    fn stage(
        &mut self,
        s: &Obj<'_>,
        pool: &MatSlots,
        filename: String,
        aliases: Option<&BTreeMap<String, String>>,
    ) -> PyResult<()> {
        let dir = s.getattr(intern!(s.py(), "out_dir"))?.extract::<PathBuf>()?;
        let source = match aliases {
            Some(files) => match files.get(&filename) {
                Some(safe) => safe,
                None => return Ok(()),
            },
            None => &filename,
        };
        let src = dir.join(source);
        if !src.exists() {
            return Ok(());
        }
        let py = s.py();
        let n = pool.reserve(py)?;
        let dst = dir.join(format!("slot_{n:05}.cdae"));
        if let Err(e) = super::staging::place_shape(py, src, dst) {
            self.returned.lock().unwrap().push(n);
            if !e.is_instance_of::<PyOSError>(py) {
                return Err(e);
            }
        } else {
            self.files.entry(filename).or_default().push(n);
        }
        Ok(())
    }

    fn assign<'py>(
        &mut self,
        conn: &Obj<'py>,
        files: &Bound<'py, PyDict>,
        reserve_serials: bool,
    ) -> PyResult<Bound<'py, PyDict>> {
        let py = conn.py();
        let out = PyDict::new(py);
        if conn
            .getattr(intern!(py, "closing"))
            .is_ok_and(|v| v.is_truthy().unwrap_or(false))
        {
            return Ok(out);
        }
        if let Some(l) = conn.getattr(intern!(py, "lease")).ok().filter(|v| !v.is_none()) {
            if !l.getattr(intern!(py, "connection"))?.is(conn) {
                return Ok(out);
            }
        }
        let s = conn.getattr(intern!(py, "s"))?;
        let pool_obj = s.getattr(intern!(py, "matslots"))?;
        let pool: PyRef<'_, MatSlots> = pool_obj.extract()?;
        let serials = s.getattr(intern!(py, "slot_serial"))?;
        let holds = conn.getattr(intern!(py, "slot_holds"))?;
        let dir = s.getattr(intern!(py, "vfs_dir"))?.extract::<String>()?;
        for (what, file) in files {
            let Some(nums) = self.files.get_mut(&file.extract::<String>()?) else {
                continue;
            };
            if let Some(&n) = nums.last() {
                // A hello can report a previously unknown hold after the worker reserved this path.
                // Keep that game's hold and let this message use its ordinary shape file.
                if pool.held(py, n)? {
                    // The legacy message would already have chosen its ordinary file.
                    // Releasing the conflicting hold later cannot grant this candidate the slot.
                    pool.published(py, n);
                    nums.pop();
                    continue;
                }
                let serial = match self.serials.remove(&n) {
                    Some(serial) => serial,
                    None => {
                        // The original counter advanced for both the transient owner and the send.
                        serials.call_method0(intern!(py, "__next__"))?;
                        serials.call_method0(intern!(py, "__next__"))?.extract()?
                    }
                };
                if reserve_serials {
                    self.serials.insert(n, serial);
                    continue;
                }
                holds.set_item(n, &serial)?;
                pool.published(py, n);
                nums.pop();
                let pair = PyList::empty(py);
                pair.append(format!("{dir}/slot_{n:05}.cdae"))?;
                pair.append(serial)?;
                out.set_item(what, pair)?;
            }
        }
        Ok(out)
    }
}

#[pymethods]
impl PreparedShapes {
    /// Legacy swaps number content before the staged skin. Keep that wire order
    /// while the build still owns the slots. An abort creates no game holds.
    fn reserve_serials(&mut self, conn: &Obj<'_>, files: &Bound<'_, PyDict>) -> PyResult<()> {
        self.assign(conn, files, true)?;
        Ok(())
    }

    /// Called on the loop only when a message is sent.
    fn claim<'py>(&mut self, conn: &Obj<'py>, files: &Bound<'py, PyDict>) -> PyResult<Bound<'py, PyDict>> {
        self.assign(conn, files, false)
    }
}

#[pyfunction]
pub(super) fn prepare_shapes(
    s: &Obj<'_>,
    kind: &str,
    geo: bool,
    aid: &Obj<'_>,
    key: &Obj<'_>,
    res: &Obj<'_>,
) -> PyResult<PreparedShapes> {
    let py = s.py();
    let pool_obj = s.getattr("matslots")?;
    let pool: PyRef<'_, MatSlots> = pool_obj.extract()?;
    let mut placed = PreparedShapes::new(&pool);
    if res.is_none() || !s.getattr("far_format")?.eq("cdae")? {
        return Ok(placed);
    }
    let x = key.get_item(0)?;
    let y = key.get_item(1)?;
    let aliases = if kind == "roads" && geo {
        res.call_method1("get", ("_swap_aliases",))?.extract::<Option<BTreeMap<String, String>>>()?
    } else { None };
    let mut stage = |name: &Obj<'_>| placed.stage(s, &pool, name.extract()?, aliases.as_ref());
    if kind != "roads" {
        if geo && res.len()? > 4 {
            let shapes = res.get_item(4)?;
            if shapes.is_truthy()? {
                for (_, name) in shapes.cast::<PyDict>()? {
                    stage(&name)?;
                }
            }
        } else if !geo && matches!(kind, "bldfar" | "bldsky" | "brfar" | "bldpack") {
            placed.stage(s, &pool, format!("{kind}_{aid}_{x}_{y}.cdae"), None)?;
        }
    } else if !geo {
        for (_, name) in py
            .import("roads")?
            .call_method1("shape_files", (aid, x, y))?
            .cast::<PyDict>()?
        {
            stage(&name)?;
        }
    } else {
        let k = py.import("geotiles")?.call_method1("key", (x, y))?;
        let names = py.import("blockworker")?.getattr("geo_names")?;
        let exact = res.call_method1("get", ("exact",))?;
        let content = res.call_method1("get", ("content",))?;
        if content.is_truthy()? {
            let parts = content.get_item(2)?.call_method1("get", ("parts",))?;
            for (what, name) in names.call1((&k,))?.cast::<PyDict>()? {
                // A late build may still send base content without its previous anchor's exact parts.
                // Only prepare pieces actually delivered to this connection.
                let piece = |p: &str| ["deckCol", "railcolS", "railcolX"].iter().any(|k| p.starts_with(k));
                if piece(what.extract::<&str>()?)
                    && (parts.is_none() || !parts.contains(&what)?)
                {
                    continue;
                }
                if !what.eq("inputs")? && !what.eq("json")? {
                    stage(&name)?;
                }
            }
        }
        if exact.is_truthy()? {
            for (_, path) in exact.cast::<PyDict>()? {
                let p = path.extract::<PathBuf>()?;
                if let Some(name) = p.file_name() {
                    stage(&name.into_pyobject(py)?.into_any())?;
                }
            }
        }
        let skin = res.call_method1("get", ("skin",))?;
        if skin.is_truthy()? {
            let variant = if skin.len()? > 1 {
                skin.get_item(1)?.cast::<PyDict>().ok().and_then(|d| d.get_item("names").ok().flatten())
            } else { None };
            let local = variant.is_some();
            let files = match variant { Some(files) => files, None => names.call1((&k, aid))? };
            for (what, name) in files.cast::<PyDict>()? {
                if !what.eq("json")? {
                    stage(&name)?;
                    // A swap may send the skin twice, with independent game holds.
                    if local || res.call_method1("get", ("content",))?.is_truthy()? {
                        stage(&name)?;
                    }
                }
            }
        }
    }
    Ok(placed)
}

#[pyfunction]
pub(super) fn prepare_shape_files(
    s: &Obj<'_>,
    files: &Bound<'_, PyDict>,
) -> PyResult<PreparedShapes> {
    let pool_obj = s.getattr(intern!(s.py(), "matslots"))?;
    let pool: PyRef<'_, MatSlots> = pool_obj.extract()?;
    let mut prepared = PreparedShapes::new(&pool);
    if s.getattr(intern!(s.py(), "far_format"))?.eq("cdae")? {
        for (_, name) in files {
            prepared.stage(s, &pool, name.extract()?, None)?;
        }
    }
    Ok(prepared)
}
