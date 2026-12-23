//! mapdata.G tuple and listed-name conversions for the mirror's path grammar.
mod core;
use self::core::{canon, foreign, npy, Grammar, Node, ROOT};
use pyo3::prelude::*;
use pyo3::types::{frozenset::PyFrozenSetBuilder, PyDict, PyFrozenSet, PyString, PyTuple};
use std::borrow::Cow;
use std::collections::HashSet;

// POSIX directory entries may have arrived via surrogateescape. Such names
// are foreign, just like every other non-ASCII component.
fn text<'a>(value: &'a Bound<'_, PyAny>) -> PyResult<&'a str> {
    let Ok(s) = value.cast::<PyString>() else {
        return Ok("");
    };
    match s.to_str() {
        Err(e) if e.is_instance_of::<pyo3::exceptions::PyUnicodeEncodeError>(value.py()) => Ok(""),
        other => other,
    }
}

#[pyclass(frozen, module = "earthfast")]
struct MirrorPaths(Grammar);

#[pymethods]
impl MirrorPaths {
    #[new]
    fn new(
        layers: Vec<String>,
        marker: String,
        pack: String,
        road: String,
        pack_mark: String,
    ) -> Self {
        Self(Grammar {
            layers,
            marker,
            pack,
            road,
            pack_mark,
        })
    }

    fn canon<'py>(
        &self,
        name: &Bound<'py, PyAny>,
        nt: bool,
    ) -> PyResult<Option<Bound<'py, PyAny>>> {
        Ok(canon(text(name)?, nt).map(|s| match s {
            Cow::Borrowed(_) => name.clone(),
            Cow::Owned(lower) => PyString::new(name.py(), &lower).into_any(),
        }))
    }

    fn npy(&self, name: &Bound<'_, PyAny>) -> PyResult<bool> {
        Ok(npy(text(name)?))
    }

    fn child<'py>(
        &self,
        parent: &Bound<'py, PyTuple>,
        name: &Bound<'py, PyAny>,
        dir: bool,
        nt: bool,
    ) -> PyResult<Bound<'py, PyTuple>> {
        let tag = parent.get_borrowed_item(0)?;
        let kind = parent.get_borrowed_item(1)?;
        let source = parent.get_borrowed_item(3)?;
        let base = parent.get_borrowed_item(4)?;
        let state: Node = (
            tag.extract()?,
            kind.extract()?,
            parent.get_borrowed_item(2)?.extract()?,
            source.extract()?,
            base.extract()?,
        );
        Ok(self
            .0
            .child(state, text(name)?, dir, nt)
            .into_pyobject(parent.py())?)
    }

    fn classify<'py>(
        &self,
        parts: &Bound<'py, PyTuple>,
        dir: bool,
        nt: bool,
    ) -> PyResult<Bound<'py, PyTuple>> {
        let mut state = ROOT;
        for (i, part) in parts.iter_borrowed().enumerate() {
            state = self
                .0
                .child(state, text(&part)?, i + 1 < parts.len() || dir, nt);
            if state.0 == "FOREIGN" {
                state = foreign(parts.len());
                break;
            }
        }
        Ok(state.into_pyobject(parts.py())?)
    }

    fn ambiguous(&self, names: &Bound<'_, PyAny>, nt: bool) -> PyResult<bool> {
        let mut seen = HashSet::new();
        for item in names.try_iter()? {
            if let Some(c) = canon(text(&item?)?, nt) {
                if !seen.insert(c.into_owned()) {
                    return Ok(true);
                }
            }
        }
        Ok(false)
    }

    fn payload<'py>(
        &self,
        kind: &str,
        members: &Bound<'py, PyDict>,
        head: Option<&[u8]>,
        nt: bool,
    ) -> PyResult<(Option<Bound<'py, PyAny>>, Option<Bound<'py, PyFrozenSet>>)> {
        let marker = members.get_item(&self.0.marker)?.filter(|v| !v.is_none());
        let mut go = PyFrozenSetBuilder::new(members.py())?;
        let readable = self
            .0
            .payload(kind, marker.is_some(), head, nt, |key| -> PyResult<()> {
                if let Some(listed) = members.get_item(key)? {
                    go.add(listed)?;
                }
                Ok(())
            })?;
        Ok((marker, readable.then(|| go.finalize())))
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("MIRROR_PATHS_ABI", 1)?;
    m.add_class::<MirrorPaths>()
}
