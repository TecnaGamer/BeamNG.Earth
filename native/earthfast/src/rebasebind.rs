use crate::rebase::{Bounds, Frame, Position, Shift};
use numpy::{PyReadonlyArray1, PyReadonlyArray2};
use pyo3::prelude::*;

fn frame(value: &Bound<'_, PyAny>) -> PyResult<Frame> {
    let o = value
        .getattr("origin")?
        .extract::<PyReadonlyArray1<'_, f64>>()?;
    let r = value
        .getattr("rot")?
        .extract::<PyReadonlyArray2<'_, f64>>()?;
    let (origin, rotation) = super::frame_of(&o, &r)?;
    Ok(Frame { origin, rotation })
}

fn bounds(bb: &Bound<'_, PyAny>) -> PyResult<Bounds> {
    if let Ok(rect) = bb.extract::<Bounds>() {
        return Ok(rect);
    }
    let [x0, y0, x1, y1] = bb.extract::<[f64; 4]>()?;
    Ok((x0, y0, x1, y1))
}

#[pyfunction]
fn rebase_bbox(
    src: &Bound<'_, PyAny>,
    dst: &Bound<'_, PyAny>,
    bb: &Bound<'_, PyAny>,
) -> PyResult<Bounds> {
    Ok(Shift {
        from: frame(src)?,
        to: frame(dst)?,
    }
    .bounds(bounds(bb)?))
}

type Rebased = (Position, Option<Position>, Position, bool);

#[pyfunction]
fn rebase_visible(
    src: &Bound<'_, PyAny>,
    dst: &Bound<'_, PyAny>,
    far: &crate::host::farstate::FarState,
    focus: Position,
    view: Option<Position>,
    first: Option<(Position, Bounds)>,
) -> PyResult<Rebased> {
    let shift = Shift {
        from: frame(src)?,
        to: frame(dst)?,
    };
    let loc = shift.location(focus, view, first);
    far.transform_shown(src.py(), |b| shift.bounds(b.into()).into())?;
    Ok((loc.focus, loc.camera, loc.projected, loc.teleport))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("REBASE_ABI", 1)?;
    m.add_function(wrap_pyfunction!(rebase_bbox, m)?)?;
    m.add_function(wrap_pyfunction!(rebase_visible, m)?)?;
    Ok(())
}
