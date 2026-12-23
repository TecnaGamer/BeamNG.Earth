//! Selection and refresh of baked regions. The host still owns the map
//! versions, keyed environment, network session and JSON/file services.
use pyo3::{
    exceptions::{PyException, PyTypeError, PyValueError},
    prelude::*,
    types::*,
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
pub(super) fn bp_expect_for<'py>(
    cx: &Ctx<'py>,
    md: &Obj<'py>,
    signature: &Obj<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = cx.py();
    let plan = py.import("plancache")?;
    let roads = py.import("roads")?;
    let out = PyDict::new(py);
    out.set_item("bake_format", cx.getattr("BAKE_FORMAT")?)?;
    out.set_item("plans_format", plan.getattr("PLANS_FORMAT")?)?;
    out.set_item("facts_format", roads.getattr("FACTS_FORMAT")?)?;
    out.set_item("frames", plan.getattr("FRAMES")?)?;
    out.set_item("signature", signature)?;
    out.set_item("switches", cx.call_method0("switches")?)?;
    let json = cx.getattr("json")?;
    let kw = PyDict::new(py);
    kw.set_item("sort_keys", true)?;
    let text = json.call_method("dumps", (md.call_method0("versions")?,), Some(&kw))?;
    out.set_item("versions", json.call_method1("loads", (text,))?)?;
    Ok(out)
}

#[pyfunction]
pub(super) fn bp_meta_init(cx: &Ctx<'_>, this: &Obj<'_>, meta: &Obj<'_>) -> PyResult<()> {
    let _ = cx;
    this.setattr("meta", meta)
}

// A failed background request must never invalidate a foreground build.
// The host context manager maintains the thread-local stale flag.
fn stale<'py>(
    cx: &Ctx<'py>,
    netfetch: &Ctx<'py>,
    body: impl FnOnce() -> PyResult<()>,
) -> PyResult<()> {
    let guard = netfetch.call_method0("stale_ok")?;
    let exit = guard.getattr("__exit__")?;
    guard.call_method0("__enter__")?;
    let py = cx.py();
    match body() {
        Ok(()) => {
            exit.call1((py.None(), py.None(), py.None()))?;
            Ok(())
        }
        Err(err) => {
            if cx
                .call_method1("_bp_exit_error", (exit, err.value(py)))?
                .is_truthy()?
            {
                Ok(())
            } else {
                Err(err)
            }
        }
    }
}

struct Refresh<'a, 'py> {
    cx: &'a Ctx<'py>,
    netfetch: &'a Ctx<'py>,
    net: &'a Obj<'py>,
    time: &'a Ctx<'py>,
    now: &'a Obj<'py>,
    backoff: &'a Obj<'py>,
    os: Obj<'py>,
    path: Obj<'py>,
}
impl<'py> Refresh<'_, 'py> {
    fn index(&self, ip: &Obj<'py>) -> PyResult<()> {
        let cx = self.cx;
        let old = cx.call_method1("_read_index", (ip,))?;
        if !old.is_none() {
            let age = self
                .time
                .call_method0("time")?
                .sub(self.path.call_method1("getmtime", (ip,))?)?;
            if !age.gt(cx.getattr("INDEX_TTL_S")?)?
                || !self.backoff.call_method1("due", (self.now,))?.is_truthy()?
            {
                return Ok(());
            }
        }
        // Validate the replacement before committing it. A failed refresh
        // leaves an existing index usable until the next backoff interval.
        let result = (|| -> PyResult<()> {
            let url = cx.getattr("RELEASE_URL")?.add("index.json")?;
            let next = ip.add(".new")?;
            cx.call_method1("_get", (self.net, url, &next, 4 << 20))?;
            if cx.call_method1("_read_index", (&next,))?.is_none() {
                return Err(PyValueError::new_err("index.json: not an index"));
            }
            self.os.call_method1("replace", (next, ip))?;
            self.backoff.call_method0("ok")?;
            Ok(())
        })();
        if let Err(err) = result {
            let py = cx.py();
            if old.is_none() || !err.is_instance_of::<PyException>(py) {
                return Err(err);
            }
            cx.call_method1(
                "_bp_except",
                (
                    err.value(py),
                    self.netfetch.getattr("refresh_failed")?,
                    cx.getattr("log")?,
                    self.backoff,
                    self.now,
                    "bake packs: index.json",
                    err.value(py),
                ),
            )?;
        }
        Ok(())
    }
    fn run(
        &self,
        dir: &Obj<'py>,
        lat: &Obj<'py>,
        lon: &Obj<'py>,
        expect: &Obj<'py>,
        got: &Bound<'py, PyList>,
    ) -> PyResult<()> {
        let cx = self.cx;
        let py = cx.py();
        let folder = self
            .path
            .call_method1("join", (dir, cx.getattr("SUBDIR")?))?;
        let kw = PyDict::new(py);
        kw.set_item("exist_ok", true)?;
        self.os.call_method("makedirs", (&folder,), Some(&kw))?;
        let ip = self.path.call_method1("join", (&folder, "index.json"))?;
        stale(cx, self.netfetch, || self.index(&ip))?;
        let index = cx.call_method1("_read_index", (&ip,))?;
        if index.is_none() {
            return Err(PyValueError::new_err("index.json unreadable"));
        }
        let math = py.import("math")?;
        let max = py.import("builtins")?.getattr("max")?;
        let mut scale: Option<Obj<'py>> = None;
        for entry in index
            .call_method1("get", ("packs", PyList::empty(py)))?
            .try_iter()?
        {
            let e = entry?;
            let bbox = e.get_item("bbox")?;
            let [s, w, n, east] = bounds(&bbox)?;
            // Latitude is fixed throughout the scan. Cache only for built-in
            // numbers so custom conversion hooks still run for each entry.
            let k = if let Some(ref cached) = scale {
                cached.clone()
            } else {
                let radians = math.call_method1("radians", (lat,))?;
                let k = cx
                    .getattr("dmath")?
                    .call_method1("cos", (radians,))?
                    .mul(111320.0)?;
                if lat.is_exact_instance_of::<PyFloat>() || lat.is_exact_instance_of::<PyInt>() {
                    scale = Some(k.clone())
                }
                k
            };
            let dy = max.call1((s.sub(lat)?, 0.0, lat.sub(n)?))?.mul(110540.0)?;
            let dx = max.call1((w.sub(lon)?, 0.0, lon.sub(east)?))?.mul(k)?;
            if math
                .call_method1("hypot", (dx, dy))?
                .gt(cx.getattr("NEAR_M")?)?
            {
                continue;
            }
            let mut meta = e.call_method1("get", ("meta",))?;
            if !meta.is_truthy()? {
                meta = PyDict::new(py).into_any()
            }
            let record = cx.call_method1("_Meta", (meta,))?;
            if !cx.call_method1("_matches", (record, expect))?.is_truthy()? {
                continue;
            }
            let dest = self
                .path
                .call_method1("join", (&folder, e.get_item("name")?))?;
            if self.path.call_method1("exists", (&dest,))?.is_truthy()?
                && self
                    .path
                    .call_method1("getsize", (&dest,))?
                    .eq(e.call_method1("get", ("size",))?)?
            {
                continue;
            }
            stale(cx, self.netfetch, || {
                let url = cx.getattr("RELEASE_URL")?.add(e.get_item("name")?)?;
                let cap = py
                    .get_type::<PyInt>()
                    .call1((e.call_method1("get", ("size", 0))?,))?
                    .add(1 << 20)?;
                cx.call_method1("_get", (self.net, url, &dest, cap))?;
                Ok(())
            })?;
            cx.getattr("log")?.call_method1(
                "info",
                (
                    "bake pack %s fetched (%.1f MB)",
                    e.get_item("name")?,
                    self.path.call_method1("getsize", (&dest,))?.div(1e6)?,
                ),
            )?;
            got.append(e.get_item("name")?)?;
        }
        Ok(())
    }
}

fn bounds<'py>(box_: &Obj<'py>) -> PyResult<[Obj<'py>; 4]> {
    if let Ok(seq) = box_.cast_exact::<PyList>() {
        if seq.len() == 4 {
            return Ok([
                seq.get_item(0)?,
                seq.get_item(1)?,
                seq.get_item(2)?,
                seq.get_item(3)?,
            ]);
        }
    }
    let mut iter = match box_.try_iter() {
        Err(err)
            if err.is_instance_of::<PyTypeError>(box_.py())
                && !box_.get_type().hasattr("__iter__")?
                && !box_.get_type().hasattr("__getitem__")? =>
        {
            return Err(PyTypeError::new_err(format!(
                "cannot unpack non-iterable {} object",
                box_.get_type().name()?
            )));
        }
        value => value?,
    };
    let mut next = |i| {
        iter.next().transpose()?.ok_or_else(|| {
            PyValueError::new_err(format!("not enough values to unpack (expected 4, got {i})"))
        })
    };
    let values = [next(0)?, next(1)?, next(2)?, next(3)?];
    if iter.next().transpose()?.is_some() {
        return Err(PyValueError::new_err(
            "too many values to unpack (expected 4)",
        ));
    }
    Ok(values)
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub(super) fn bp_sync<'py>(
    cx: &Ctx<'py>,
    dir: &Obj<'py>,
    net: &Obj<'py>,
    md: &Obj<'py>,
    lat: &Obj<'py>,
    lon: &Obj<'py>,
    signature: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let py = cx.py();
    let time = py.import("time")?;
    let now = if now.is_none() {
        time.call_method0("monotonic")?
    } else {
        now.clone()
    };
    let revisit = py.import("revisit")?;
    let state = cx.getattr("_sync")?;
    let got = PyList::empty(py);
    if state.get_item("busy")?.is_truthy()?
        || now.sub(state.get_item("at")?)?.lt(cx.getattr("CHECK_S")?)?
        || net.is_none()
        || md.is_none()
        || revisit.call_method0("endpoint_session")?.is_truthy()?
    {
        return Ok(got);
    }
    let expect = cx.call_method1("_expect_for", (md, signature))?;
    let versions = expect.get_item("versions")?;
    if versions.is_truthy()? {
        for v in versions.call_method0("values")?.try_iter()? {
            if v?.is_none() {
                state.set_item(
                    "at",
                    now.sub(cx.getattr("CHECK_S")?)?
                        .add(cx.getattr("CHECK_RETRY_S")?)?,
                )?;
                return Ok(got);
            }
        }
    }
    state.set_item("at", &now)?;
    state.set_item("busy", true)?;
    let nf = py.import("netfetch")?;
    let mut backoff = state.get_item("backoff")?;
    if backoff.is_none() {
        backoff = nf.call_method1(
            "Backoff",
            (cx.getattr("CHECK_S")?, cx.getattr("INDEX_TTL_S")?.div(4)?),
        )?;
        state.set_item("backoff", &backoff)?;
    }
    let result = (|| -> PyResult<()> {
        let os = cx.getattr("os")?;
        let refresh = Refresh {
            cx,
            netfetch: &nf,
            net,
            time: &time,
            now: &now,
            backoff: &backoff,
            path: os.getattr("path")?,
            os,
        };
        refresh.run(dir, lat, lon, &expect, &got)
    })();
    let reported = match result {
        Err(err) if err.is_instance_of::<PyException>(py) => (|| -> PyResult<()> {
            cx.call_method1(
                "_bp_except",
                (
                    err.value(py),
                    cx.getattr("log")?.getattr("info")?,
                    "bake packs: %s: %s",
                    err.get_type(py).getattr("__name__")?,
                    err.value(py),
                ),
            )?;
            Ok(())
        })(),
        other => other,
    };
    state.set_item("busy", false)?;
    reported?;
    Ok(got)
}
