//! Keep the elevation callback between coordinate generation and projection.
//! Custom frames own their transforms, including their broadcast semantics.
use crate::terrainblock::{block_coordinates, block_up};
use pyo3::prelude::*;

type Obj<'py> = Bound<'py, PyAny>;
#[pyfunction]
fn terrain_surface<'py>(
    py: Python<'py>,
    frame: &Obj<'py>,
    native: bool,
    elev_fn: &Obj<'py>,
    xs: &Obj<'py>,
    ys: &Obj<'py>,
    keep: Option<&Obj<'py>>,
) -> PyResult<(Obj<'py>, Obj<'py>)> {
    let np = py.import("numpy")?;
    let cast = |a: &Obj<'py>| np.call_method1("asarray", (a, "float64"));
    let xs = cast(xs)?;
    let ys = cast(ys)?;
    let shape = (ys.len()?, xs.len()?);
    let broadcast = |a: &Obj<'py>| np.call_method1("broadcast_to", (cast(a)?, shape));
    let (lat, lon) = if native {
        let (la, lo) = block_coordinates(
            py,
            xs.extract()?,
            ys.extract()?,
            frame.getattr("origin")?.extract()?,
            frame.getattr("rot")?.extract()?,
        )?;
        (la.into_any(), lo.into_any())
    } else {
        let col = ys.call_method1("reshape", (-1, 1))?;
        let p = frame.call_method1("enu_to_geodetic", (&xs, col, 0.0))?;
        (broadcast(&p.get_item(0)?)?, broadcast(&p.get_item(1)?)?)
    };
    let elev = elev_fn.call1((&lat, &lon))?;
    if let Some(k) = keep {
        k.set_item("lat", &lat)?;
        k.set_item("lon", &lon)?;
    }
    let up = if native {
        let z = broadcast(&elev)?;
        block_up(
            py,
            lat.extract()?,
            lon.extract()?,
            z.extract()?,
            frame.getattr("origin")?.extract()?,
            frame.getattr("rot")?.extract()?,
        )?
        .into_any()
    } else {
        let points = frame.call_method1("geodetic_to_enu", (&lat, &lon, &elev))?;
        cast(&points.get_item(2)?)?
    };
    Ok((elev, up))
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("TERRAIN_SURFACE_ABI", 1)?;
    m.add_function(wrap_pyfunction!(terrain_surface, m)?)
}
