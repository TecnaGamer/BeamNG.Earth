//! Fuel and EV candidate scans over Overture place columns. The hot path
//! borrows NumPy UCS-4 buffers. Sparse output values keep Python's str and
//! float conversions (notably for float32 confidence and object columns).
mod core;
use self::core::{charging, Charger, Fuel, Rules};
use numpy::{PyReadonlyArray2, PyUntypedArrayMethods};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFloat, PyList, PyString};
use std::collections::HashSet;

struct Column<'py> {
    values: Option<Bound<'py, PyAny>>,
    codes: Option<PyReadonlyArray2<'py, u32>>,
}

impl<'py> Column<'py> {
    fn get(
        attrs: &Bound<'py, PyDict>,
        views: &Bound<'py, PyDict>,
        key: &str,
        n: usize,
    ) -> PyResult<Self> {
        let values = attrs.get_item(key)?;
        let codes = views
            .get_item(key)?
            .map(|a| a.extract::<PyReadonlyArray2<u32>>())
            .transpose()?
            .filter(|a| a.shape()[0] == n && a.is_c_contiguous());
        Ok(Self { values, codes })
    }

    fn scalar(&self, py: Python<'py>, i: usize) -> PyResult<Bound<'py, PyString>> {
        if let Some(a) = &self.values {
            let v = a.get_item(i)?;
            if !v.is_none() {
                return v.str();
            }
        }
        Ok(PyString::new(py, ""))
    }

    // Resolve strides and validate the contiguous slice once per column, not per place.
    fn reader(&self) -> PyResult<Reader<'_, 'py>> {
        let rows = match &self.codes {
            Some(a) => Some((a.as_slice()?, a.shape()[1])),
            None => None,
        };
        Ok(Reader { column: self, rows })
    }

    fn confidence(&self, py: Python<'py>, i: usize) -> PyResult<f64> {
        let val = self.scalar(py, i)?;
        if val.is_empty()? {
            return Ok(1.0);
        }
        match py.get_type::<PyFloat>().call1((val,)) {
            Ok(x) => x.extract(),
            Err(e) if e.is_instance_of::<pyo3::exceptions::PyValueError>(py) => Ok(1.0),
            Err(e) => Err(e),
        }
    }
}

struct Reader<'a, 'py> {
    column: &'a Column<'py>,
    rows: Option<(&'a [u32], usize)>,
}

impl<'py> Reader<'_, 'py> {
    fn read(&self, py: Python<'py>, i: usize, s: &mut String) -> PyResult<()> {
        s.clear();
        if let Some((values, w)) = self.rows {
            let row = &values[i * w..(i + 1) * w];
            // Trim only right padding. An interior NUL is part of a NumPy scalar.
            let end = row.iter().rposition(|&c| c != 0).map_or(0, |j| j + 1);
            for &c in &row[..end] {
                s.push(char::from_u32(c).unwrap_or(char::REPLACEMENT_CHARACTER));
            }
        } else if self.column.values.is_some() {
            s.push_str(&self.column.scalar(py, i)?.to_string_lossy());
        }
        Ok(())
    }
}

#[pyclass(frozen, module = "earthfast")]
struct PlaceRules(Rules);

#[pymethods]
impl PlaceRules {
    #[new]
    fn new(
        gas: HashSet<String>,
        closed: HashSet<String>,
        fuel_ids: HashSet<String>,
        store_ids: HashSet<String>,
        fuel_names: HashSet<String>,
        store_names: HashSet<String>,
    ) -> Self {
        Self(Rules {
            gas,
            closed,
            fuel_ids,
            store_ids,
            fuel_names,
            store_names,
        })
    }

    fn classify(
        &self,
        category: &Bound<PyString>,
        taxonomy: &Bound<PyString>,
        id: &Bound<PyString>,
        status: &Bound<PyString>,
        brand: &Bound<PyString>,
    ) -> Option<Fuel> {
        self.0.fuel(
            &category.to_string_lossy(),
            &taxonomy.to_string_lossy(),
            &id.to_string_lossy(),
            &status.to_string_lossy(),
            &brand.to_string_lossy(),
        )
    }

    fn charging(&self, category: &Bound<PyString>, taxonomy: &Bound<PyString>) -> bool {
        charging(&category.to_string_lossy(), &taxonomy.to_string_lossy())
    }

    /// A name matcher selects the EV pass. Only fuel-station rows need the
    /// Unicode word-boundary regex, and explicit charging rows take precedence.
    fn scan<'py>(
        &self,
        n: usize,
        attrs: &Bound<'py, PyDict>,
        views: &Bound<'py, PyDict>,
        ev: Option<&Bound<'py, PyAny>>,
    ) -> PyResult<Bound<'py, PyList>> {
        let py = attrs.py();
        let col = |k| Column::get(attrs, views, k, n);
        let cats = col("basic_category")?;
        let tax = col("taxonomy")?;
        let statuses = col("operating_status")?;
        let ids = col("brand_wikidata")?;
        let brands = col("brand_name")?;
        let names = col("name")?;
        let conf = col("confidence")?;
        let sources = col("src_dataset")?;
        let (cats, tax, statuses) = (cats.reader()?, tax.reader()?, statuses.reader()?);
        let (id_rows, brand_rows) = (ids.reader()?, brands.reader()?);
        let can_skip_names = (names.codes.is_some() || names.values.is_none())
            && (brands.codes.is_some() || brands.values.is_none());
        let out = PyList::empty(py);
        let (mut cat, mut taxonomy, mut status, mut id, mut brand) = (
            String::new(),
            String::new(),
            String::new(),
            String::new(),
            String::new(),
        );
        for i in 0..n {
            if let Some(matcher) = ev {
                statuses.read(py, i, &mut status)?;
                if self.0.closed.contains(&status) {
                    continue;
                }
                cats.read(py, i, &mut cat)?;
                tax.read(py, i, &mut taxonomy)?;
                let decision = self.0.charger(&cat, &taxonomy);
                // For generic columns still ask for both values in source
                // order, preserving errors from ragged or object columns.
                if decision == Charger::Other && can_skip_names {
                    continue;
                }
                let name = names.scalar(py, i)?;
                let label = brands.scalar(py, i)?;
                if decision == Charger::Direct
                    || (decision == Charger::CheckName
                        && (matcher.call1((&name,))?.is_truthy()?
                            || matcher.call1((&label,))?.is_truthy()?))
                {
                    out.append((i, name, label))?;
                }
            } else {
                cats.read(py, i, &mut cat)?;
                tax.read(py, i, &mut taxonomy)?;
                id_rows.read(py, i, &mut id)?;
                statuses.read(py, i, &mut status)?;
                brand_rows.read(py, i, &mut brand)?;
                if let Some(fuel) = self.0.fuel(&cat, &taxonomy, &id, &status, &brand) {
                    out.append((
                        i,
                        fuel,
                        conf.confidence(py, i)?,
                        names.scalar(py, i)?,
                        brands.scalar(py, i)?,
                        ids.scalar(py, i)?,
                        sources.scalar(py, i)?,
                    ))?;
                }
            }
        }
        Ok(out)
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("PLACE_CANDIDATES_ABI", 1)?;
    m.add_class::<PlaceRules>()
}
