//! One synchronous pass on the connection's event loop. Drop the state
//! guard before handing a future, a tile or a cache key back to the host.
use super::pump::{Lookahead, Pick, Workers};
use super::*;

#[pyclass]
pub(super) struct Builds {
    state: Py<FarState>,
    aid: i64,
    top: i64,
    slots: Workers,
    grades: Vec<bool>,
    selected: Option<Arc<TRec>>,
}

impl Builds {
    pub(super) fn start(
        state: Py<FarState>,
        py: Python<'_>,
        aid: i64,
        workers: usize,
        cap: usize,
        top: i64,
    ) -> PyResult<(Self, Vec<Py<PyAny>>)> {
        let (grades, pending) = {
            let st = state.get().lock(py)?;
            st.inflight
                .iter()
                .map(|(_, (f, t))| (St::graded(t, top), f.clone_ref(py)))
                .unzip()
        };
        Ok((
            Self {
                state,
                aid,
                top,
                slots: Workers::new(workers, cap),
                grades,
                selected: None,
            },
            pending,
        ))
    }
}

#[pymethods]
impl Builds {
    fn observed(&mut self, done: Vec<bool>) -> PyResult<()> {
        if self.grades.len() != done.len() {
            return Err(PyRuntimeError::new_err(
                "far build observations changed length",
            ));
        }
        for (graded, ready) in self.grades.drain(..).zip(done) {
            self.slots.observe(graded, ready);
        }
        Ok(())
    }

    fn select(&mut self, restoring: &Bound<'_, PySet>) -> PyResult<Option<Py<PyAny>>> {
        let py = restoring.py();
        let state = self.state.get();
        let pick = self.slots.pick();
        if pick == Pick::Full {
            return Ok(None);
        }
        let mut st = state.lock(py)?;
        let take = |st: &mut St, graded| {
            st.next_tile(state.ga(), self.aid, graded, self.top, restoring.as_any())
        };
        let mut next = take(&mut st, pick == Pick::Any)?;
        if next.is_none() && pick == Pick::PreferUngraded {
            next = take(&mut st, true)?;
        }
        drop(st);
        self.selected = next;
        Ok(self.selected.as_ref().map(|t| t.obj.clone_ref(py)))
    }

    fn submitted(&mut self, py: Python<'_>, future: Py<PyAny>, done: bool) -> PyResult<()> {
        let t = self
            .selected
            .take()
            .ok_or_else(|| PyRuntimeError::new_err("no far tile selected"))?;
        let state = self.state.get();
        self.slots.observe(St::graded(&t, self.top), done);
        let mut st = state.lock(py)?;
        let ck = st.ck(state.ga(), self.aid, &t.key);
        st.inflight.insert(ck, (future, t));
        drop(st);
        Ok(())
    }
}

#[pyclass]
pub(super) struct Images {
    state: Py<FarState>,
    aid: i64,
    now: f64,
    plan: Lookahead,
    tiles: Vec<Arc<TRec>>,
    index: usize,
}

impl Images {
    pub(super) fn start(state: Py<FarState>, py: Python<'_>, aid: i64, now: f64) -> PyResult<Self> {
        let cfg = &state.get().cfg;
        let plan = Lookahead::new(
            cfg.imagery_prefetch,
            cfg.spare_per_pass,
            cfg.prefetch_again,
            cfg.spare_again,
        );
        let tiles = {
            let mut st = state.get().lock(py)?;
            if st.prefetched.len() > cfg.prefetched_max {
                st.prefetched.clear();
            }
            let start = st.qi.min(st.queue.len());
            let end = start
                .saturating_add(cfg.imagery_prefetch)
                .saturating_add(cfg.prefetch_spare)
                .min(st.queue.len());
            st.queue[start..end].to_vec()
        };
        Ok(Self {
            state,
            aid,
            now,
            plan,
            tiles,
            index: 0,
        })
    }

    fn key(&self, t: &TRec) -> Ck {
        let aid = if t.kind == Kind::Global {
            self.state.get().ga()
        } else {
            self.aid
        };
        (aid, t.key.clone())
    }
}

#[pymethods]
impl Images {
    fn candidate<'py>(&self, py: Python<'py>) -> PyResult<Option<Bound<'py, PyTuple>>> {
        if self.plan.priority(self.index).is_none() {
            return Ok(None);
        }
        self.tiles
            .get(self.index)
            .map(|t| ck_tuple(py, &self.key(t)))
            .transpose()
    }

    fn checked(&mut self, py: Python<'_>, cached: bool) -> PyResult<Option<(Py<PyAny>, bool)>> {
        let i = self.index;
        let Some(t) = self.tiles.get(i) else {
            return Ok(None);
        };
        self.index += 1;
        if cached {
            return Ok(None);
        }
        let key = self.key(t);
        let mut st = self.state.get().lock(py)?;
        let last = st.prefetched.get(&key).copied();
        let Some(soon) = self.plan.claim(i, self.now, last) else {
            return Ok(None);
        };
        // Claim before dispatch, including when the host subsequently raises.
        st.prefetched.insert(key, self.now);
        Ok(Some((t.obj.clone_ref(py), soon)))
    }
}
