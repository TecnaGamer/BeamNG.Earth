//! Bind the server's frame, terrain and outline providers to the river
//! planner. Arrays stay in provider order; the plan may query both banks.
mod core;
use self::core::{Banks, Bed, Channel, Point};
use numpy::{
    ndarray::Array2, AllowTypeChange, IntoPyArray, PyArray1, PyArray2, PyArrayLikeDyn,
    PyReadonlyArray1, PyReadonlyArray2, PyUntypedArrayMethods,
};
use pyo3::{exceptions::PyValueError, prelude::*};

type XY<'py> = PyReadonlyArray2<'py, f64>;
type Coords<'py> = Bound<'py, PyArray2<f64>>;
type Heights<'py> = Bound<'py, PyArray1<f64>>;
type Mask<'py> = Bound<'py, PyArray1<bool>>;
type BankConfig = (f64, f64, f64, usize, usize, [usize; 2]);
type BedConfig = (f64, (f64, f64), (f64, f64), (f64, f64), f64);
type ChannelInput<'py> = (String, Vec<String>, XY<'py>, PyReadonlyArray1<'py, f64>);

fn invalid() -> PyErr {
    PyValueError::new_err("invalid river geometry or probe count")
}

fn points<'a>(a: &'a XY<'_>) -> PyResult<&'a [Point]> {
    if a.shape()[1] != 2 || !a.is_c_contiguous() {
        return Err(invalid());
    }
    Ok(a.as_slice()?.as_chunks::<2>().0)
}

fn array(py: Python<'_>, p: Vec<Point>) -> PyResult<Coords<'_>> {
    Ok(Array2::from_shape_vec((p.len(), 2), p.into_flattened())
        .map_err(|_| invalid())?
        .into_pyarray(py))
}

fn values<'py, T: numpy::Element + Copy + for<'a> FromPyObject<'a, 'py> + 'py>(
    obj: &Bound<'py, PyAny>,
    count: usize,
) -> PyResult<Vec<T>> {
    let a = obj.extract::<PyArrayLikeDyn<'_, T, AllowTypeChange>>()?;
    let v = a.as_array();
    if v.len() != count {
        return Err(invalid());
    }
    Ok(v.iter().copied().collect())
}

// Providers may supply a single constant elevation, depth or clearance.
fn field(obj: &Bound<'_, PyAny>, count: usize) -> PyResult<Vec<f64>> {
    let a = obj.extract::<PyArrayLikeDyn<'_, f64, AllowTypeChange>>()?;
    let v = a.as_array();
    if v.len() == 1 {
        return Ok(vec![*v.first().unwrap(); count]);
    }
    if v.len() != count {
        return Err(invalid());
    }
    Ok(v.iter().copied().collect())
}

#[pyfunction]
fn river_resample<'py>(
    py: Python<'py>,
    xy: XY<'py>,
    step: f64,
) -> PyResult<(Coords<'py>, Heights<'py>)> {
    let p = points(&xy)?;
    let (q, at) = py
        .detach(|| core::resample(p, step, libm::hypot, crate::dm::interp))
        .ok_or_else(invalid)?;
    Ok((array(py, q)?, at.into_pyarray(py)))
}

#[pyfunction]
fn river_smooth<'py>(
    py: Python<'py>,
    v: PyReadonlyArray1<'py, f64>,
    window: usize,
    average: usize,
) -> PyResult<Heights<'py>> {
    if window == 0 || average == 0 {
        return Err(invalid());
    }
    let data = v.as_slice()?;
    Ok(py
        .detach(|| core::smooth(data, window, average))
        .into_pyarray(py))
}

fn project<'py>(
    py: Python<'py>,
    frame: &Bound<'py, PyAny>,
    p: &[Point],
) -> PyResult<(Bound<'py, PyAny>, Bound<'py, PyAny>)> {
    let axis = |i: usize| {
        p.iter()
            .map(|pt| pt[i])
            .collect::<Vec<_>>()
            .into_pyarray(py)
    };
    let ll = frame.call_method1(
        "enu_to_geodetic",
        (axis(0), axis(1), vec![0.; p.len()].into_pyarray(py)),
    )?;
    Ok((ll.get_item(0)?, ll.get_item(1)?))
}

fn banks((base, max, step, window, average, _): BankConfig) -> PyResult<Banks> {
    if !(max >= 1. && step > 0.) || window == 0 || average == 0 {
        return Err(invalid());
    }
    Ok(Banks {
        base,
        max,
        step,
        window,
        average,
    })
}

fn measure<'py>(
    py: Python<'py>,
    frame: &Bound<'py, PyAny>,
    p: &[Point],
    outline: &Bound<'py, PyAny>,
    cfg: &Banks,
    look: [usize; 2],
) -> PyResult<(Vec<f64>, Option<Coords<'py>>)> {
    if outline.is_none() || p.len() < 2 {
        return Ok((vec![cfg.base; p.len()], None));
    }
    let inside = |q: &[Point]| values::<bool>(&outline.call1(project(py, frame, q)?)?, q.len());
    let here = inside(p)?;
    let cross = cfg.transects(p, &here, libm::hypot).ok_or_else(invalid)?;
    let side = |sign| cross.scan(p, sign, look, inside, invalid);
    let left = side(1.)?;
    let right = side(-1.)?;
    let (w, c) = py.detach(|| cfg.shape(p, &cross, &left, &right));
    Ok((w, Some(array(py, c)?)))
}

#[pyfunction]
fn river_lalo<'py>(
    py: Python<'py>,
    frame: &Bound<'py, PyAny>,
    xy: XY<'py>,
) -> PyResult<(Bound<'py, PyAny>, Bound<'py, PyAny>)> {
    project(py, frame, points(&xy)?)
}

#[pyfunction]
fn river_widths<'py>(
    py: Python<'py>,
    frame: &Bound<'py, PyAny>,
    xy: XY<'py>,
    outline: &Bound<'py, PyAny>,
    config: BankConfig,
) -> PyResult<(Heights<'py>, Option<Coords<'py>>)> {
    let (w, c) = measure(py, frame, points(&xy)?, outline, &banks(config)?, config.5)?;
    Ok((w.into_pyarray(py), c))
}

#[pyfunction]
#[allow(clippy::too_many_arguments, clippy::type_complexity)]
fn river_nodes<'py>(
    py: Python<'py>,
    frame: &Bound<'py, PyAny>,
    xy: XY<'py>,
    water: &Bound<'py, PyAny>,
    dem: &Bound<'py, PyAny>,
    outline: &Bound<'py, PyAny>,
    carved: &Bound<'py, PyAny>,
    clearance: &Bound<'py, PyAny>,
    channel: (f64, f64),
    config: BankConfig,
    settings: BedConfig,
) -> PyResult<(
    Option<Coords<'py>>,
    Heights<'py>,
    Heights<'py>,
    Heights<'py>,
    Mask<'py>,
)> {
    let cfg = banks(config)?;
    let (outlier, depth, pad, road, carved_above) = settings;
    if !(depth.0 <= depth.1) {
        return Err(invalid());
    }
    let bed = Bed {
        outlier,
        depth,
        pad,
        road,
        carved_above,
    };
    let p = points(&xy)?;
    let n = p.len();
    let (lat, lon) = project(py, frame, p)?;
    let wet: Vec<_> = field(&water.call1((&lat, &lon))?, n)?
        .into_iter()
        .map(|d| d > 0.)
        .collect();
    let mut levels = {
        let probes = core::probes(p, channel.0);
        let heights = values::<f64>(&dem.call1(project(py, frame, &probes)?)?, probes.len())?;
        py.detach(|| core::levels(&heights, cfg.window, channel.1))
    };
    let (mut width, centre) = measure(py, frame, p, outline, &cfg, config.5)?;
    let centre_array = centre.as_ref().unwrap_or(&xy);
    if !carved.is_none() {
        let c = centre_array.extract::<XY>()?;
        let z = field(&carved.call1(project(py, frame, points(&c)?)?)?, n)?;
        bed.carve(&mut levels, &z);
    }
    let enu = frame.call_method1("geodetic_to_enu", (lat, lon, levels.into_pyarray(py)))?;
    let z = values::<f64>(&enu.get_item(2)?, n)?;
    let clear = if clearance.is_none() {
        None
    } else {
        Some(field(&clearance.call1((centre_array,))?, n)?)
    };
    let depth = bed.finish(&mut width, cfg.base, clear.as_deref());
    Ok((
        centre,
        z.into_pyarray(py),
        width.into_pyarray(py),
        depth.into_pyarray(py),
        wet.into_pyarray(py),
    ))
}

#[pyfunction]
fn river_confluences<'py>(
    py: Python<'py>,
    rivers: Vec<ChannelInput<'py>>,
) -> PyResult<Vec<Mask<'py>>> {
    let channels = rivers
        .iter()
        .map(|(kind, ids, xy, w)| {
            let kind = match kind.as_str() {
                "river" => 0,
                "canal" => 1,
                "stream" => 2,
                _ => return Err(invalid()),
            };
            let centres = points(xy)?;
            let widths = w.as_slice()?;
            if widths.len() != centres.len() {
                return Err(invalid());
            }
            Ok(Channel {
                kind,
                ids,
                centres,
                widths,
            })
        })
        .collect::<PyResult<Vec<_>>>()?;
    let masks = py.detach(|| core::confluences(&channels, libm::hypot));
    Ok(masks.into_iter().map(|v| v.into_pyarray(py)).collect())
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("RIVER_LINES_ABI", 2)?;
    m.add_function(wrap_pyfunction!(river_resample, m)?)?;
    m.add_function(wrap_pyfunction!(river_smooth, m)?)?;
    m.add_function(wrap_pyfunction!(river_lalo, m)?)?;
    m.add_function(wrap_pyfunction!(river_widths, m)?)?;
    m.add_function(wrap_pyfunction!(river_nodes, m)?)?;
    m.add_function(wrap_pyfunction!(river_confluences, m)?)
}
