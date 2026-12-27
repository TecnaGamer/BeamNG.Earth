//! Slot writers are serialized by the server's event loop. Ownership is by
//! lease identity, never just by key. Keep waiter registration live until
//! the drain actually runs so pruning cannot remove a requested anchor. Rules O1 to O6: end of this file.
use pyo3::class::gc::{PyTraverseError, PyVisit};
use pyo3::exceptions::{PyAssertionError, PyAttributeError, PyException, PyRuntimeError};
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::types::{PyBool, PyDict, PyInt, PyIterator, PySet, PyString, PyTuple, PyType};

type Obj<'py> = Bound<'py, PyAny>;
const KINDS: [&str; 4] = ["build", "retex", "renew", "restore"];

pyo3::create_exception!(farowner, AnchorGone, PyRuntimeError);

/// Keep unbounded generation counters and the exact key and future objects.
/// A waiting task may itself refer back to its lease.
#[pyclass(module = "farowner", get_all)]
struct Lease {
    ck: Py<PyAny>,
    kind: Py<PyAny>,
    gen: Py<PyAny>,
    attempt: Py<PyAny>,
    fut: Py<PyAny>,
    snow_gen: Py<PyAny>,
    dirty: Py<PyAny>,
    event: Py<PyAny>,
    cm_seq: Py<PyAny>,
}

#[pymethods]
impl Lease {
    #[new]
    fn new(
        py: Python<'_>,
        ck: Py<PyAny>,
        kind: Py<PyAny>,
        gen: Py<PyAny>,
        snow_gen: Py<PyAny>,
    ) -> PyResult<Self> {
        let no = PyBool::new(py, false).to_owned().into_any();
        Ok(Self {
            ck,
            kind,
            attempt: gen.clone_ref(py),
            gen,
            fut: py.None(),
            snow_gen,
            dirty: no.clone().unbind(),
            event: no.unbind(),
            cm_seq: 0i32.into_pyobject(py)?.into_any().unbind(),
        })
    }

    // Drop a displaced value only after its slot is visible to a reentrant finalizer.
    #[setter]
    fn set_ck(slf: &Bound<'_, Self>, value: Py<PyAny>) {
        let old = std::mem::replace(&mut slf.borrow_mut().ck, value);
        drop(old);
    }
    #[setter]
    fn set_kind(slf: &Bound<'_, Self>, value: Py<PyAny>) {
        let old = std::mem::replace(&mut slf.borrow_mut().kind, value);
        drop(old);
    }
    #[setter]
    fn set_gen(slf: &Bound<'_, Self>, value: Py<PyAny>) {
        let old = std::mem::replace(&mut slf.borrow_mut().gen, value);
        drop(old);
    }
    #[setter]
    fn set_attempt(slf: &Bound<'_, Self>, value: Py<PyAny>) {
        let old = std::mem::replace(&mut slf.borrow_mut().attempt, value);
        drop(old);
    }
    #[setter]
    fn set_fut(slf: &Bound<'_, Self>, value: Py<PyAny>) {
        let old = std::mem::replace(&mut slf.borrow_mut().fut, value);
        drop(old);
    }
    #[setter]
    fn set_snow_gen(slf: &Bound<'_, Self>, value: Py<PyAny>) {
        let old = std::mem::replace(&mut slf.borrow_mut().snow_gen, value);
        drop(old);
    }
    #[setter]
    fn set_dirty(slf: &Bound<'_, Self>, value: Py<PyAny>) {
        let old = std::mem::replace(&mut slf.borrow_mut().dirty, value);
        drop(old);
    }
    #[setter]
    fn set_event(slf: &Bound<'_, Self>, value: Py<PyAny>) {
        let old = std::mem::replace(&mut slf.borrow_mut().event, value);
        drop(old);
    }
    #[setter]
    fn set_cm_seq(slf: &Bound<'_, Self>, value: Py<PyAny>) {
        let old = std::mem::replace(&mut slf.borrow_mut().cm_seq, value);
        drop(old);
    }

    fn __traverse__(&self, visit: PyVisit<'_>) -> Result<(), PyTraverseError> {
        for item in [
            &self.ck,
            &self.kind,
            &self.gen,
            &self.attempt,
            &self.fut,
            &self.snow_gen,
            &self.dirty,
            &self.event,
            &self.cm_seq,
        ] {
            visit.call(item)?;
        }
        Ok(())
    }

    fn __clear__(&mut self, py: Python<'_>) {
        for item in [
            &mut self.ck,
            &mut self.kind,
            &mut self.gen,
            &mut self.attempt,
            &mut self.fut,
            &mut self.snow_gen,
            &mut self.dirty,
            &mut self.event,
            &mut self.cm_seq,
        ] {
            *item = py.None();
        }
    }

    fn __repr__(slf: &Bound<'_, Self>) -> PyResult<Py<PyAny>> {
        let py = slf.py();
        let template = intern!(
            py,
            "Lease({0.ck!r}, {0.kind}, gen {0.gen}, attempt {0.attempt})"
        );
        Ok(template
            .call_method1(intern!(py, "format"), (slf,))?
            .unbind())
    }
}

macro_rules! attr {
    ($obj:expr,$name:literal) => {
        $obj.getattr(intern!($obj.py(), $name))?
    };
}

// The module's own functions, kept at import. They call each other by module
// name, so a replacement set on the module is still used.
static OWN: PyOnceLock<Vec<Py<PyAny>>> = PyOnceLock::new();
const CALLED: [&str; 9] = [
    "busy", "holds", "waiting", "wake", "drain", "admit", "dispatch", "release", "bind",
];
const BUSY: usize = 0;
const HOLDS: usize = 1;
const WAITING: usize = 2;
const WAKE: usize = 3;
const DRAIN: usize = 4;
const ADMIT: usize = 5;
const DISPATCH: usize = 6;
const RELEASE: usize = 7;
const BIND: usize = 8;

fn global<'py>(api: &Bound<'py, PyModule>, name: &Bound<'py, PyString>) -> PyResult<Obj<'py>> {
    match api.dict().get_item(name)? {
        Some(value) => Ok(value),
        None => api.getattr(name),
    }
}

/// The replacement of one of CALLED, or None while the module has its own.
fn replaced<'py>(
    api: &Bound<'py, PyModule>,
    which: usize,
    name: &Bound<'py, PyString>,
) -> PyResult<Option<Obj<'py>>> {
    let now = global(api, name)?;
    let own = OWN.get(api.py()).is_some_and(|own| now.is(&own[which]));
    Ok((!own).then_some(now))
}

macro_rules! own {
    ($api:expr, $which:ident, $name:literal) => {
        replaced($api, $which, intern!($api.py(), $name))?
    };
}

mod executor;

fn is_kind(kind: &Obj<'_>, name: &Bound<'_, PyString>) -> PyResult<bool> {
    // A plain string is equal to itself, and most kinds are the interned names.
    Ok((kind.is(name) && kind.is_exact_instance_of::<PyString>()) || kind.eq(name)?)
}

fn differs(kind: &Obj<'_>, name: &Bound<'_, PyString>) -> PyResult<bool> {
    if kind.is_exact_instance_of::<PyString>() {
        return Ok(!is_kind(kind, name)?);
    }
    kind.ne(name)
}

fn lease_kind<'py>(lease: &Obj<'py>) -> PyResult<Obj<'py>> {
    if let Ok(lease) = lease.cast_exact::<Lease>() {
        return Ok(lease.try_borrow()?.kind.bind(lease.py()).clone());
    }
    lease.getattr(intern!(lease.py(), "kind"))
}

fn counter<'py>(s: &Obj<'py>, key: &Bound<'py, PyString>) -> PyResult<Obj<'py>> {
    match s.getattr(key) {
        Err(e) if e.is_instance_of::<PyAttributeError>(s.py()) => {
            Ok(0i32.into_pyobject(s.py())?.into_any())
        }
        other => other,
    }
}

/// Is ck a tuple of plain numbers and texts, as every real slot key? Looking such
/// a key up twice cannot be seen from Python.
fn plain(ck: &Obj<'_>) -> bool {
    ck.cast_exact::<PyTuple>().is_ok_and(|key| {
        key.iter_borrowed()
            .all(|v| v.is_exact_instance_of::<PyInt>() || v.is_exact_instance_of::<PyString>())
    })
}

/// table.pop(ck, default)
fn take<'py>(table: &Obj<'py>, ck: &Obj<'py>, default: Obj<'py>) -> PyResult<Obj<'py>> {
    match table.cast_exact::<PyDict>() {
        Ok(items) if plain(ck) => match items.get_item(ck)? {
            Some(value) => {
                items.del_item(ck)?;
                Ok(value)
            }
            None => Ok(default),
        },
        _ => table.call_method1(intern!(table.py(), "pop"), (ck, default)),
    }
}

fn add(items: &Obj<'_>, ck: &Obj<'_>) -> PyResult<()> {
    if let Ok(set) = items.cast_exact::<PySet>() {
        return set.add(ck);
    }
    items
        .call_method1(intern!(items.py(), "add"), (ck,))
        .map(|_| ())
}

fn discard(items: &Obj<'_>, ck: &Obj<'_>) -> PyResult<()> {
    if let Ok(set) = items.cast_exact::<PySet>() {
        set.discard(ck)?;
    } else {
        items.call_method1(intern!(items.py(), "discard"), (ck,))?;
    }
    Ok(())
}

fn next_generation<'py>(api: &Bound<'py, PyModule>, s: &Obj<'py>) -> PyResult<Obj<'py>> {
    static COUNT: PyOnceLock<Py<PyType>> = PyOnceLock::new();
    let py = s.py();
    let gen = attr!(s, "far_gen");
    // init's own itertools.count never ends. Anything else goes through next().
    if gen.get_type().is(COUNT.import(py, "itertools", "count")?) {
        if let Some(value) = gen.cast::<PyIterator>()?.clone().next() {
            return value;
        }
    }
    global(api, intern!(py, "_builtins"))?.call_method1(intern!(py, "next"), (gen,))
}

#[pyfunction]
fn init(s: &Obj<'_>) -> PyResult<()> {
    let py = s.py();
    for name in ["far_owner", "far_deleting", "far_waiters"] {
        s.setattr(name, PyDict::new(py))?;
    }
    s.setattr("far_draining", PySet::empty(py)?)?;
    s.setattr(
        "far_gen",
        py.import("itertools")?.call_method1("count", (1,))?,
    )?;
    if !s.hasattr("tile_inflight")? {
        s.setattr("tile_inflight", PyDict::new(py))?;
    }
    for name in ["restoring", "renewing"] {
        if !s.hasattr(name)? {
            s.setattr(name, PySet::empty(py)?)?;
        }
    }
    Ok(())
}

#[pyfunction]
fn busy(s: &Obj<'_>, ck: &Obj<'_>) -> PyResult<bool> {
    Ok(attr!(s, "far_owner").contains(ck)? || attr!(s, "far_deleting").contains(ck)?)
}

fn is_busy(api: &Bound<'_, PyModule>, s: &Obj<'_>, ck: &Obj<'_>) -> PyResult<bool> {
    match own!(api, BUSY, "busy") {
        Some(f) => f.call1((s, ck))?.is_truthy(),
        None => busy(s, ck),
    }
}

#[pyfunction(pass_module)]
fn admit<'py>(
    api: &Bound<'py, PyModule>,
    s: &Obj<'py>,
    ck: &Obj<'py>,
    kind: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = s.py();
    if !global(api, intern!(py, "KINDS"))?.contains(kind)? {
        return Err(PyAssertionError::new_err((kind.clone().unbind(),)));
    }
    if is_busy(api, s, ck)?
        || !s
            .call_method1(intern!(py, "far_live"), (ck,))?
            .is_truthy()?
    {
        return Ok(py.None().into_bound(py));
    }
    let gen = next_generation(api, s)?;
    let snow = if is_kind(kind, intern!(py, "restore"))? {
        py.None().into_bound(py)
    } else {
        counter(s, intern!(py, "snow_gen"))?
    };
    let mut lease = Lease::new(
        py,
        ck.clone().unbind(),
        kind.clone().unbind(),
        gen.unbind(),
        snow.unbind(),
    )?;
    lease.cm_seq = counter(s, intern!(py, "cm_seq"))?.unbind();
    let lease = Bound::new(py, lease)?.into_any();
    attr!(s, "far_owner").set_item(ck, &lease)?;
    if is_kind(kind, intern!(py, "restore"))? {
        add(&attr!(s, "restoring"), ck)?;
    } else if is_kind(kind, intern!(py, "renew"))? {
        add(&attr!(s, "renewing"), ck)?;
    }
    Ok(lease)
}

#[pyfunction]
fn bind(s: &Obj<'_>, lease: &Obj<'_>, fut: &Obj<'_>) -> PyResult<()> {
    let py = s.py();
    if let Ok(value) = lease.cast_exact::<Lease>() {
        let old = std::mem::replace(&mut value.try_borrow_mut()?.fut, fut.clone().unbind());
        drop(old);
    } else {
        lease.setattr(intern!(py, "fut"), fut)?;
    }
    if differs(&lease_kind(lease)?, intern!(py, "restore"))? && holds(s, lease)? {
        attr!(s, "tile_inflight").set_item(lease_key(lease)?, fut)?;
    }
    Ok(())
}

fn lease_key<'py>(lease: &Obj<'py>) -> PyResult<Obj<'py>> {
    if let Ok(lease) = lease.cast_exact::<Lease>() {
        return Ok(lease.try_borrow()?.ck.bind(lease.py()).clone());
    }
    lease.getattr(intern!(lease.py(), "ck"))
}

fn owner<'py>(s: &Obj<'py>, ck: &Obj<'py>) -> PyResult<Obj<'py>> {
    let table = attr!(s, "far_owner");
    if let Ok(items) = table.cast_exact::<PyDict>() {
        return Ok(items
            .get_item(ck)?
            .unwrap_or_else(|| s.py().None().into_bound(s.py())));
    }
    table.call_method1(intern!(s.py(), "get"), (ck,))
}

#[pyfunction]
fn holds(s: &Obj<'_>, lease: &Obj<'_>) -> PyResult<bool> {
    Ok(!lease.is_none() && owner(s, &lease_key(lease)?)?.is(lease))
}

#[pyfunction(pass_module)]
fn regen<'py>(api: &Bound<'py, PyModule>, s: &Obj<'py>, lease: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = s.py();
    if let Ok(value) = lease.cast_exact::<Lease>() {
        let gen = next_generation(api, s)?.unbind();
        Lease::set_attempt(value, gen);
        let seq = counter(s, intern!(py, "cm_seq"))?.unbind();
        Lease::set_cm_seq(value, seq);
        if differs(&lease_kind(lease)?, intern!(py, "restore"))? {
            let snow = counter(s, intern!(py, "snow_gen"))?.unbind();
            Lease::set_snow_gen(value, snow);
        }
        return Ok(value.try_borrow()?.attempt.bind(py).clone());
    }
    lease.setattr(intern!(py, "attempt"), next_generation(api, s)?)?;
    lease.setattr(intern!(py, "cm_seq"), counter(s, intern!(py, "cm_seq"))?)?;
    if attr!(lease, "kind").ne(intern!(py, "restore"))? {
        lease.setattr(
            intern!(py, "snow_gen"),
            counter(s, intern!(py, "snow_gen"))?,
        )?;
    }
    lease.getattr(intern!(py, "attempt"))
}

#[pyfunction(pass_module)]
fn release(api: &Bound<'_, PyModule>, s: &Obj<'_>, lease: &Obj<'_>) -> PyResult<bool> {
    let held = match own!(api, HOLDS, "holds") {
        Some(f) => f.call1((s, lease))?.is_truthy()?,
        None => holds(s, lease)?,
    };
    if !held {
        return Ok(false);
    }
    let py = s.py();
    let ck = lease_key(lease)?;
    attr!(s, "far_owner").del_item(&ck)?;
    take(&attr!(s, "tile_inflight"), &ck, py.None().into_bound(py))?;
    discard(&attr!(s, "restoring"), &ck)?;
    discard(&attr!(s, "renewing"), &ck)?;
    awaken(api, s, &ck)?;
    Ok(true)
}

fn awaken(api: &Bound<'_, PyModule>, s: &Obj<'_>, ck: &Obj<'_>) -> PyResult<()> {
    match own!(api, WAKE, "wake") {
        Some(f) => f.call1((s, ck)).map(|_| ()),
        None => wake(api, s, ck),
    }
}

#[pyfunction]
fn join<'py>(s: &Obj<'py>, ck: &Obj<'py>) -> PyResult<Obj<'py>> {
    let holder = owner(s, ck)?;
    if let Ok(value) = holder.cast_exact::<Lease>() {
        return Ok(value.try_borrow()?.fut.bind(s.py()).clone());
    }
    if holder.is_none() {
        Ok(holder)
    } else {
        holder.getattr(intern!(s.py(), "fut"))
    }
}

fn deletes<'py>(s: &Obj<'py>, ck: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = s.py();
    let table = attr!(s, "far_deleting");
    if let Ok(items) = table.cast_exact::<PyDict>() {
        if let Some(n) = items.get_item(ck)? {
            return Ok(n);
        }
        return Ok(0i32.into_pyobject(py)?.into_any());
    }
    table.call_method1(intern!(py, "get"), (ck, 0))
}

#[pyfunction]
fn deleting(s: &Obj<'_>, ck: &Obj<'_>) -> PyResult<()> {
    let n = deletes(s, ck)?.add(1)?;
    attr!(s, "far_deleting").set_item(ck, n)
}

#[pyfunction(pass_module)]
fn deleted(api: &Bound<'_, PyModule>, s: &Obj<'_>, ck: &Obj<'_>) -> PyResult<()> {
    let py = s.py();
    let n = deletes(s, ck)?.sub(1)?;
    if n.gt(0)? {
        return attr!(s, "far_deleting").set_item(ck, n);
    }
    take(&attr!(s, "far_deleting"), ck, py.None().into_bound(py))?;
    awaken(api, s, ck)
}

#[pyfunction]
fn waiting<'py>(s: &Obj<'py>, ck: &Obj<'py>) -> PyResult<Obj<'py>> {
    let holder = owner(s, ck)?;
    let py = s.py();
    let deleting = attr!(s, "far_deleting").contains(ck)?;
    if deleting || holder.is_none() {
        return Ok(PyBool::new(py, deleting).to_owned().into_any());
    }
    let kind = lease_kind(&holder)?;
    if kind.is_exact_instance_of::<PyString>() {
        let restore = is_kind(&kind, intern!(py, "restore"))?;
        return Ok(PyBool::new(py, restore).to_owned().into_any());
    }
    kind.rich_compare(intern!(py, "restore"), pyo3::basic::CompareOp::Eq)
}

fn is_waiting(api: &Bound<'_, PyModule>, s: &Obj<'_>, ck: &Obj<'_>) -> PyResult<bool> {
    match own!(api, WAITING, "waiting") {
        Some(f) => f.call1((s, ck))?.is_truthy(),
        None => waiting(s, ck)?.is_truthy(),
    }
}

#[pyfunction(pass_module)]
fn wake(api: &Bound<'_, PyModule>, s: &Obj<'_>, ck: &Obj<'_>) -> PyResult<()> {
    if is_waiting(api, s, ck)?
        || !attr!(s, "far_waiters").contains(ck)?
        || attr!(s, "far_draining").contains(ck)?
    {
        return Ok(());
    }
    let py = s.py();
    let event_loop = match executor::helpers(py)?
        .asyncio
        .bind(py)
        .call_method0(intern!(py, "get_running_loop"))
    {
        Ok(value) => value,
        Err(e) if e.is_instance_of::<PyRuntimeError>(py) => py.None().into_bound(py),
        Err(e) => return Err(e),
    };
    if event_loop.is_none() {
        match own!(api, DRAIN, "drain") {
            Some(f) => f.call1((s, ck)).map(|_| ())?,
            None => drain(api, s, ck)?,
        }
    } else {
        add(&attr!(s, "far_draining"), ck)?;
        event_loop.call_method1(
            intern!(py, "call_soon"),
            (global(api, intern!(py, "drain"))?, s, ck),
        )?;
    }
    Ok(())
}

#[pyfunction(pass_module)]
fn drain(api: &Bound<'_, PyModule>, s: &Obj<'_>, ck: &Obj<'_>) -> PyResult<()> {
    let py = s.py();
    let draining = attr!(s, "far_draining");
    if plain(ck) {
        discard(&draining, ck)?;
    } else {
        draining.call_method1(intern!(py, "discard"), (ck,))?;
    }
    if is_waiting(api, s, ck)? {
        return Ok(());
    }
    // Detach the queue first. Reentrant requests register on a new one.
    let none = PyTuple::empty(py).into_any();
    let pending = take(&attr!(s, "far_waiters"), ck, none)?;
    for cb in pending.try_iter()? {
        if let Err(e) = cb?.call0() {
            if !e.is_instance_of::<PyException>(py) {
                return Err(e);
            }
        }
    }
    Ok(())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    let api = PyModule::new(m.py(), "farowner")?;
    api.setattr("_builtins", m.py().import("builtins")?)?;
    api.add("FAR_LEASE_ABI", 1)?;
    api.add("KINDS", PyTuple::new(m.py(), KINDS)?)?;
    api.add("AnchorGone", m.py().get_type::<AnchorGone>())?;
    api.add("Lease", m.py().get_type::<Lease>())?;
    api.add_function(wrap_pyfunction!(init, &api)?)?;
    api.add_function(wrap_pyfunction!(busy, &api)?)?;
    api.add_function(wrap_pyfunction!(admit, &api)?)?;
    api.add_function(wrap_pyfunction!(bind, &api)?)?;
    api.add_function(wrap_pyfunction!(holds, &api)?)?;
    api.add_function(wrap_pyfunction!(regen, &api)?)?;
    api.add_function(wrap_pyfunction!(release, &api)?)?;
    api.add_function(wrap_pyfunction!(join, &api)?)?;
    api.add_function(wrap_pyfunction!(deleting, &api)?)?;
    api.add_function(wrap_pyfunction!(deleted, &api)?)?;
    api.add_function(wrap_pyfunction!(waiting, &api)?)?;
    api.add_function(wrap_pyfunction!(wake, &api)?)?;
    api.add_function(wrap_pyfunction!(drain, &api)?)?;
    api.add_function(wrap_pyfunction!(executor::dispatch, &api)?)?;
    api.add_function(wrap_pyfunction!(executor::start, &api)?)?;
    api.add_function(wrap_pyfunction!(executor::after, &api)?)?;
    let mut own = Vec::with_capacity(CALLED.len());
    for name in CALLED {
        own.push(api.getattr(name)?.unbind());
    }
    let _ = OWN.set(m.py(), own);
    m.add_submodule(&api)?;
    m.add("FAR_OWNER_ABI", 1)
}

// The ownership rules, as written for the Python table this file replaces:
//
// Far-tile slot ownership (tq259): ONE lease table on the event loop answers "who writes far tile slot ck?".
//
// A far tile slot ck = (anchorId, key) has its files under names shared across its builds (tile_name, its texture and road
// mask, its pooled slot link). Five writers can produce them: an ordinary build (Server.tile, from the streamer, the
// graded wait or the coarse prebuild), a live re-render (_retex_pump), a renewal (renew_slot: restamp or rebuild), a bulk
// restore (maybe_restore, native restore_batches), and the eviction's queued delete (it unlinks them). Each used to ask
// its own table by KEY (tile_inflight, restoring, renewing, the delete worker's re-check) and to clear it by key, so a
// finishing writer could untrack or race the next one (Codex d258-winter / r242c #1, #2, #3a).
//
// Invariants (the whole mechanism; test_far_owner_races enumerates them):
//   O1 one owner: at any instant ck has at most one Lease (admitted on the loop by admit(), never while another lease
//      holds ck or a delete of ck's files runs); a lease has a server-wide generation taken at admission, and every write
//      attempt under it (a renewal's rebuild: regen()) a new one.
//   O2 only the holder acts: release(lease), and so every publish (Server._tile_done, restore_publish, finish_renewal),
//      acts only while far_owner[ck] is that very lease; a finished writer whose lease is gone changes nothing.
//   O3 joiners never start a second writer: a request for an owned ck joins the holder's future (build, re-render,
//      renewal); a request for a ck under a restore or a running delete waits (after()) and is asked again once ck is free
//      (the restored record then serves it, or a build starts).
//   O4 deletes never overlap a writer: a queued delete of ck's files is dispatched only while ck is neither cached nor
//      owned, and admit() refuses ck until its dispatched deletes are done (far_deleting).
//   O5 anchor lifetime (Codex r259 #2): admit() refuses a slot whose anchor is gone (s.far_live: a local slot's anchor
//      still in s.anchors; a global slot is shared by every anchor and outlives each). Server.prune keeps an anchor while
//      any lease, dispatched delete or waiting request (far_waiters) of its local slots exists, and the waiters stay
//      registered until drain() runs them (wake() only schedules it), so a request can never be re-asked for a pruned
//      anchor whose files prune has queued for deletion untagged.
//   O6 dirty intent (Codex r259 #4): a re-render asked while ck has a writer (Server.retex_request) marks that lease
//      dirty; its release then marks the slot's record stale and asks again (Server._far_redo), so an input that changed
//      after the writer read it is never lost because the writer installs a fresh record.
// tile_inflight (ck -> the holder's future: builds, re-renders, renewals), restoring and renewing are kept as views of
// the table for their readers (native farstate next_tile / reserve_restore, farselect's coarse prebuild, matslots
// reclaim). This module alone changes tile_inflight and renewing. restoring has two more writers, both in the one loop
// turn of Server.maybe_restore (nothing else runs between them): native FarState.reserve_restore adds the candidates it
// reserves, and maybe_restore drops those admit() refused (unless a restore lease holds them); an admitted restore lease
// owns its entry from then on (admit adds it, release discards it). Not a single writer (Codex r259 nit, r259b).
