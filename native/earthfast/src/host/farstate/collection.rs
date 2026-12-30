//! Snapshot the exact work the event loop polls, then claim only results
//! still attached to those futures and tile records. None means retry in the
//! host. No Python service runs while a state guard is held.
use super::*;

type Entry = (Ck, Py<PyAny>, Arc<TRec>);

#[pyclass(frozen)]
pub(super) struct Collection {
    state: Py<FarState>,
    aid: i64,
    entries: Vec<Entry>,
}

impl Collection {
    pub(super) fn start(
        state: Py<FarState>,
        py: Python<'_>,
        aid: i64,
    ) -> PyResult<Option<(Self, Vec<Py<PyAny>>)>> {
        let entries: Vec<_> = {
            let Some(st) = state.get().try_collection()? else {
                return Ok(None);
            };
            st.inflight
                .iter()
                .map(|(ck, (f, t))| (ck.clone(), f.clone_ref(py), t.clone()))
                .collect()
        };
        let pending = entries.iter().map(|(_, f, _)| f.clone_ref(py)).collect();
        Ok(Some((
            Self {
                state,
                aid,
                entries,
            },
            pending,
        )))
    }

    fn entry(&self, index: usize) -> PyResult<&Entry> {
        self.entries
            .get(index)
            .ok_or_else(|| pyo3::exceptions::PyIndexError::new_err("far completion"))
    }
}

#[pymethods]
impl Collection {
    fn claim<'py>(
        &self,
        py: Python<'py>,
        ready: Vec<bool>,
    ) -> PyResult<Option<Bound<'py, PyList>>> {
        if ready.len() != self.entries.len() {
            return Err(pyo3::exceptions::PyValueError::new_err(
                "one result per far future",
            ));
        }
        let mut taken = Vec::new();
        {
            let Some(mut st) = self.state.get().try_collection()? else {
                return Ok(None);
            };
            for (i, done) in ready.into_iter().enumerate() {
                if !done {
                    continue;
                }
                let (ck, f, t) = &self.entries[i];
                if st
                    .inflight
                    .get(ck)
                    .is_some_and(|(now, tile)| now.is(f) && Arc::ptr_eq(tile, t))
                {
                    st.inflight.remove(ck);
                    taken.push(i);
                }
            }
        }
        let rows = PyList::empty(py);
        for i in taken {
            let (ck, f, t) = &self.entries[i];
            rows.append((
                i,
                ck_tuple(py, ck)?,
                f.bind(py),
                t.obj.bind(py),
                t.kind == Kind::Global,
                t.kind == Kind::Piece,
            ))?;
        }
        Ok(Some(rows))
    }

    #[getter]
    fn services(&self, py: Python<'_>) -> (Py<PyAny>, Py<PyAny>, bool) {
        let cfg = &self.state.get().cfg;
        (
            cfg.log.clone_ref(py),
            cfg.slot_number.clone_ref(py),
            cfg.far_trace,
        )
    }

    fn wanted(&self, i: usize) -> PyResult<Option<bool>> {
        let (ck, _, t) = self.entry(i)?;
        let state = self.state.get();
        let Some(st) = state.try_collection()? else {
            return Ok(None);
        };
        Ok(Some(delivery::wanted(
            *ck == st.ck(state.ga(), self.aid, &t.key),
            st.desired.contains_key(&t.key),
            st.shown.contains_key(ck),
            st.sent.contains_key(&t.key),
        )))
    }

    fn first_failure(&self, i: usize) -> PyResult<Option<bool>> {
        let (_, _, t) = self.entry(i)?;
        let Some(st) = self.state.get().try_collection()? else {
            return Ok(None);
        };
        Ok(Some(!st.failed.contains(&t.key)))
    }

    fn fail(&self, i: usize) -> PyResult<Option<bool>> {
        let (_, _, t) = self.entry(i)?;
        let Some(mut st) = self.state.get().try_collection()? else {
            return Ok(None);
        };
        st.failed.insert(t.key.clone());
        Ok(Some(true))
    }

    fn retry(&self, i: usize) -> PyResult<Option<bool>> {
        let (_, _, t) = self.entry(i)?;
        let Some(mut st) = self.state.get().try_collection()? else {
            return Ok(None);
        };
        st.restore_wait.push(t.clone());
        Ok(Some(true))
    }

    fn renewed(&self, i: usize, future: Py<PyAny>) -> PyResult<Option<bool>> {
        let (ck, _, t) = self.entry(i)?;
        let Some(mut st) = self.state.get().try_collection()? else {
            return Ok(None);
        };
        // A reentrant renewal may already have installed a replacement.
        if !st.inflight.contains_key(ck) {
            st.inflight.insert(ck.clone(), (future, t.clone()));
        }
        Ok(Some(true))
    }

    fn sent(&self, i: usize) -> PyResult<Option<bool>> {
        let (_, _, t) = self.entry(i)?;
        let Some(mut st) = self.state.get().try_collection()? else {
            return Ok(None);
        };
        st.sent.insert(t.key.clone(), t.clone());
        Ok(Some(true))
    }

    fn count(&self, i: usize) -> PyResult<Option<(i64, bool)>> {
        let (_, _, t) = self.entry(i)?;
        let Some(mut st) = self.state.get().try_collection()? else {
            return Ok(None);
        };
        st.batch.sent += 1;
        if t.kind == Kind::Piece {
            if let Some(p) = &t.poly {
                st.ppolys.insert(t.key.clone(), p.clone());
            }
        }
        Ok(Some((st.batch.sent, delivery::progress(st.batch.sent))))
    }

    fn remaining(&self) -> PyResult<Option<usize>> {
        let Some(st) = self.state.get().try_collection()? else {
            return Ok(None);
        };
        Ok(Some(
            st.groups
                .iter()
                .map(|g| g.0.iter().filter(|k| !st.sent.contains_key(*k)).count())
                .sum(),
        ))
    }

    #[staticmethod]
    fn publication(failed: bool, cached: bool, published: bool, renew: bool) -> &'static str {
        use delivery::Publication::*;
        match delivery::publication(failed, cached, published, renew) {
            Failed => "failed",
            Retry => "retry",
            Renew => "renew",
            Cached => "cached",
            Fresh => "fresh",
        }
    }

    #[staticmethod]
    fn check_texture(material: bool, stale: bool, first_ramp: bool) -> bool {
        delivery::check_texture(material, stale, first_ramp)
    }
}

#[pyfunction]
pub(super) fn frame_fits(pending: usize, bytes: usize, limit: usize) -> bool {
    delivery::fits(pending, bytes, limit)
}
