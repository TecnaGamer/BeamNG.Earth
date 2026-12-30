//! Temporary adapter for budget's process-local state and shared memory.
//! Only owned row copies cross the boundary. Do not borrow shared memory
//! as a Rust slice, including while holding the GIL.
mod records;
use pyo3::{
    prelude::*,
    types::{PyBytes, PyFloat, PyInt, PySlice},
};
use records::{Row, Table, WIDTH};

struct Buffer<'a, 'py>(&'a Bound<'py, PyAny>);

impl<'py> Buffer<'_, 'py> {
    fn span(&self, slot: usize) -> Option<Bound<'py, PySlice>> {
        if slot >= records::FIRST_RETIREMENT + records::RETIREMENTS {
            return None;
        }
        let start = slot * WIDTH;
        Some(PySlice::new(
            self.0.py(),
            start as isize,
            (start + WIDTH) as isize,
            1,
        ))
    }
}

impl Table for Buffer<'_, '_> {
    fn read(&self, slot: usize) -> Option<Row> {
        let chunk = self.0.get_item(self.span(slot)?).ok()?;
        let copy = self.0.py().get_type::<PyBytes>().call1((chunk,)).ok()?;
        copy.cast::<PyBytes>().ok()?.as_bytes().try_into().ok()
    }

    fn write(&mut self, slot: usize, data: Row) -> Option<()> {
        let span = self.span(slot)?;
        if self.0.len().ok()? < (slot + 1) * WIDTH {
            return None;
        }
        self.0.set_item(span, PyBytes::new(self.0.py(), &data)).ok()
    }
}

fn number(value: &Bound<'_, PyAny>) -> Option<f64> {
    value
        .py()
        .get_type::<PyFloat>()
        .call1((value,))
        .ok()?
        .extract()
        .ok()
}

#[pyfunction]
fn memory_publish(
    buf: &Bound<'_, PyAny>,
    pid: i64,
    mb: &Bound<'_, PyAny>,
    now: f64,
    fresh: f64,
    mut slot: Option<usize>,
) -> (bool, Option<usize>) {
    let ok = records::publish(&mut Buffer(buf), &mut slot, pid, || number(mb), now, fresh);
    (ok.is_some(), slot)
}

#[pyfunction]
fn memory_total(data: &[u8], now: f64, fresh: f64) -> (f64, usize) {
    records::total(data, now, fresh)
}

#[pyfunction]
fn memory_ask(buf: &Bound<'_, PyAny>, target: &Bound<'_, PyAny>, clock: &Bound<'_, PyAny>) -> bool {
    records::ask(&mut Buffer(buf), || {
        Some((number(target)?, clock.call0().ok()?.extract().ok()?))
    })
    .is_some()
}

#[pyfunction]
fn memory_retire(
    buf: &Bound<'_, PyAny>,
    procs: &Bound<'_, PyAny>,
    now: f64,
    mut cursor: usize,
) -> (bool, usize) {
    // Advance per successful write, even if the iterator or a later
    // conversion fails. Skip a missing birth without touching the pid.
    let int = buf.py().get_type::<PyInt>();
    let mut write = || -> Option<()> {
        for entry in procs.try_iter().ok()? {
            let entry = entry.ok()?;
            let mut pair = entry.try_iter().ok()?;
            let pid = pair.next()?.ok()?;
            let birth = pair.next()?.ok()?;
            if pair.next().is_some() {
                return None;
            }
            if birth.is_none() {
                continue;
            }
            let pid = int.call1((pid,)).ok()?;
            let birth = int.call1((birth,)).ok()?;
            records::retire(
                &mut Buffer(buf),
                cursor,
                pid.extract().ok(),
                birth.extract().ok(),
                now,
            )?;
            cursor = cursor.checked_add(1)?;
        }
        Some(())
    };
    (write().is_some(), cursor)
}

#[pyfunction]
fn memory_asked(
    data: &[u8],
    mut seen: i64,
    mb: f64,
    floor: f64,
    identity: Option<(i64, Option<i64>, bool, bool)>,
) -> (i64, bool, Option<String>) {
    let held = records::requested(data, identity);
    let reason = records::asked(data, &mut seen, mb, floor, held);
    (seen, held, reason)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("MEM_RECORD_ABI", 1)?;
    m.add(
        "MEM_RECORD_LAYOUT",
        (records::READINGS, records::RETIREMENTS, WIDTH),
    )?;
    m.add_function(wrap_pyfunction!(memory_publish, m)?)?;
    m.add_function(wrap_pyfunction!(memory_total, m)?)?;
    m.add_function(wrap_pyfunction!(memory_ask, m)?)?;
    m.add_function(wrap_pyfunction!(memory_retire, m)?)?;
    m.add_function(wrap_pyfunction!(memory_asked, m)?)?;
    Ok(())
}
