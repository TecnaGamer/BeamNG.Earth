//! Projection and raster callbacks for the deterministic placement kernels.
mod core;
use numpy::{
    ndarray::Array2, IntoPyArray, PyArray1, PyArray2, PyArrayMethods, PyReadonlyArray1,
    PyReadonlyArray2, PyUntypedArrayMethods,
};
use pyo3::{exceptions::PyValueError, prelude::*, types::PyDict};

type Obj<'py> = Bound<'py, PyAny>;
type Array<'py, T> = Bound<'py, PyArray1<T>>;

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("VEG_SCATTER_ABI", 1)?;
    m.add_function(wrap_pyfunction!(veg_hash_grid, m)?)?;
    m.add_function(wrap_pyfunction!(veg_dilate, m)?)?;
    m.add_function(wrap_pyfunction!(veg_place, m)?)?;
    Ok(())
}

#[pyfunction]
fn veg_hash_grid<'py>(
    py: Python<'py>,
    a: PyReadonlyArray1<'py, u64>,
    b: PyReadonlyArray1<'py, u64>,
    salt: u64,
) -> PyResult<Array<'py, f64>> {
    let (a, b) = (a.as_slice()?, b.as_slice()?);
    if a.len() != b.len() {
        return Err(PyValueError::new_err("grid hash input lengths differ"));
    }
    let kernel = || {
        a.iter()
            .zip(b)
            .map(|(&i, &j)| core::uniform(i, j, salt))
            .collect::<Vec<_>>()
    };
    let out = if a.len() >= 8192 {
        py.detach(kernel)
    } else {
        kernel()
    };
    Ok(PyArray1::from_vec(py, out))
}

#[pyfunction]
fn veg_dilate<'py>(
    py: Python<'py>,
    m: PyReadonlyArray2<'py, bool>,
    radius: isize,
) -> PyResult<Bound<'py, PyArray2<bool>>> {
    let shape = (m.shape()[0], m.shape()[1]);
    let input = m.as_slice()?;
    let out = py.detach(|| core::dilate(input, shape.1, radius.max(0) as usize));
    Ok(Array2::from_shape_vec(shape, out)
        .map_err(|e| PyValueError::new_err(e.to_string()))?
        .into_pyarray(py))
}

fn rules(module: &Obj<'_>) -> PyResult<core::Rules> {
    let wc = module.getattr("WC")?;
    let code = |name: &str| wc.get_item(name)?.extract::<u8>();
    let nat = module.getattr("natural")?;
    let mut probability = [(0., 0.); 256];
    for (key, value) in module.getattr("SCATTER_P")?.cast_into::<PyDict>()?.iter() {
        probability[usize::from(key.extract::<u8>()?)] = value.extract()?;
    }
    Ok(core::Rules {
        cover: [
            code("tree")?,
            code("bare")?,
            code("shrub")?,
            code("grass")?,
            code("moss")?,
            code("built")?,
        ],
        ground: [
            nat.getattr("GROUND_SANDY")?.extract()?,
            nat.getattr("GROUND_ICE")?.extract()?,
            nat.getattr("GROUND_ROCKY")?.extract()?,
        ],
        understory: module.getattr("UNDERSTORY")?.extract()?,
        bush_min: module.getattr("BUSH_MIN_M")?.extract()?,
        tree_min: module.getattr("TREE_MIN_M")?.extract()?,
        edge_p: module.getattr("EDGE_P")?.extract()?,
        probability,
    })
}

fn land<'py>(
    lc: &Obj<'py>,
    lon: &Array<'py, f64>,
    lat: &Array<'py, f64>,
    n: usize,
) -> PyResult<PyReadonlyArray1<'py, u8>> {
    let raw = lc.call_method1("sample", (lon, lat))?;
    let out = if let Ok(a) = raw.cast::<PyArray1<u8>>() {
        if a.is_c_contiguous() {
            a.clone()
        } else {
            a.call_method0("copy")?.cast_into()?
        }
    } else {
        let np = lc.py().import("numpy")?;
        np.call_method1("ascontiguousarray", (raw, np.getattr("uint8")?))?
            .cast_into()?
    };
    if out.len() != n {
        return Err(PyValueError::new_err(
            "land cover length differs from sample count",
        ));
    }
    Ok(out.try_readonly()?)
}

type Coords<'py> = (Array<'py, f64>, Array<'py, f64>);
type Columns<'py> = (
    Array<'py, f64>,
    Array<'py, f64>,
    Array<'py, f64>,
    Array<'py, u8>,
    Array<'py, u8>,
    Array<'py, f32>,
    Array<'py, f32>,
    Array<'py, f32>,
    Array<'py, f64>,
    Array<'py, f64>,
);

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn veg_place<'py>(
    module: &Obj<'py>,
    owner: &Obj<'py>,
    lc: &Obj<'py>,
    bounds: [f64; 4],
    step: f64,
    chm: &Obj<'py>,
    mask: PyReadonlyArray2<'py, bool>,
    hs: PyReadonlyArray2<'py, f32>,
    edge: bool,
    nat: Option<PyReadonlyArray2<'py, u8>>,
) -> PyResult<Option<Columns<'py>>> {
    let py = module.py();
    if mask.shape() != hs.shape() || nat.as_ref().is_some_and(|a| a.shape() != hs.shape()) {
        return Err(PyValueError::new_err(
            "canopy and placement masks differ in shape",
        ));
    }
    let raster = core::Canopy {
        transform: [
            chm.getattr("x0")?.extract()?,
            chm.getattr("y0")?.extract()?,
            chm.getattr("dx")?.extract()?,
            chm.getattr("dy")?.extract()?,
        ],
        width: hs.shape()[1],
        height: hs.shape()[0],
        mask: mask.as_slice()?,
        heights: hs.as_slice()?,
        ground: nat.as_ref().map(|a| a.as_slice()).transpose()?,
    };
    let rules = rules(module)?;
    let grid = py
        .detach(|| core::Grid::generate(bounds, step, edge, &raster, &rules))
        .ok_or_else(|| PyValueError::new_err("invalid vegetation scatter grid"))?;
    let cells = grid.cells;
    if edge && cells.is_empty() {
        return Ok(None);
    }
    let px = PyArray1::from_vec(py, grid.x);
    let py_m = PyArray1::from_vec(py, grid.y);
    let project = module.getattr("_to4326")?;
    let (lon, lat): Coords = project.call1((&px, &py_m))?.extract()?;
    let cover = land(lc, &lon, &lat, cells.len())?;
    let (ax, ay) = (px.try_readonly()?, py_m.try_readonly()?);
    let (x, y, classes) = (ax.as_slice()?, ay.as_slice()?, cover.as_slice()?);
    let mut plan = py.detach(|| core::Plan::choose(&cells, x, y, classes, &raster, &rules, edge));

    // The same four cardinal queries as before, even when no bare rock
    // passes the probability draw. Keep only a byte of votes per point.
    let subset = |indices: &[usize], data: &[f64], delta: f64| {
        PyArray1::from_vec(
            py,
            indices
                .iter()
                .map(|&i| {
                    if delta == 0. {
                        data[i]
                    } else {
                        data[i] + delta
                    }
                })
                .collect(),
        )
    };
    if !plan.bare.is_empty() {
        let d = module.getattr("BUILT_NEAR_M")?.extract::<f64>()?;
        let mut votes = vec![0u8; plan.bare.len()];
        for (dx, dy) in [(d, 0.), (-d, 0.), (0., d), (0., -d)] {
            let (lo, la): Coords = project
                .call1((subset(&plan.bare, x, dx), subset(&plan.bare, y, dy)))?
                .extract()?;
            let nearby = land(lc, &lo, &la, plan.bare.len())?;
            for (count, &code) in votes.iter_mut().zip(nearby.as_slice()?) {
                *count += u8::from(code == rules.cover[5]);
            }
        }
        plan.exclude_town(&votes);
    }
    if plan.keep.is_empty() {
        return Ok(None);
    }
    let (al, ab) = (lon.try_readonly()?, lat.try_readonly()?);
    let (lo, la) = (al.as_slice()?, ab.as_slice()?);
    if lo.len() != cells.len() || la.len() != cells.len() {
        return Err(PyValueError::new_err(
            "projected coordinates differ in length",
        ));
    }
    if !edge {
        let beach = plan.beach(&rules);
        if !beach.is_empty() {
            let indices = beach
                .iter()
                .map(|&i| plan.keep[i].index)
                .collect::<Vec<_>>();
            let cover = PyArray1::from_vec(py, beach.iter().map(|&i| plan.keep[i].class).collect());
            let sand = module
                .call_method1(
                    "_scatter_sand",
                    (
                        lc,
                        cover,
                        subset(&indices, x, 0.),
                        subset(&indices, y, 0.),
                        subset(&indices, la, 0.),
                    ),
                )?
                .extract::<PyReadonlyArray1<'_, bool>>()?;
            let sand = sand.as_slice()?;
            if sand.len() != indices.len() {
                return Err(PyValueError::new_err("sand mask length differs"));
            }
            plan.reject(&beach, |k, _| sand[k]);
        }
        let rocks = plan.rocks(&rules);
        if !rocks.is_empty() && !owner.getattr("dem")?.is_none() {
            let indices = rocks
                .iter()
                .map(|&i| plan.keep[i].index)
                .collect::<Vec<_>>();
            let slope =
                owner.call_method1("_slope", (subset(&indices, x, 0.), subset(&indices, y, 0.)))?;
            if !slope.is_none() {
                let values = slope.extract::<PyReadonlyArray1<'_, f64>>()?;
                if values.len() != indices.len() {
                    return Err(PyValueError::new_err("slope sample length differs"));
                }
                plan.slope(
                    &cells,
                    &rocks,
                    values.as_slice()?,
                    module.getattr("ROCK_SLOPE")?.extract()?,
                );
            }
        }
    }
    if plan.keep.is_empty() {
        return Ok(None);
    }
    let kinds = [
        module.getattr("KIND_BUSH")?.extract()?,
        module.getattr("KIND_ROCK")?.extract()?,
    ];
    let a = py.detach(|| core::Items::make(&plan, &cells, lo, la, edge, kinds));
    Ok(Some((
        PyArray1::from_vec(py, a.lon),
        PyArray1::from_vec(py, a.lat),
        PyArray1::from_vec(py, a.size),
        PyArray1::from_vec(py, a.kind),
        PyArray1::from_vec(py, a.class),
        PyArray1::from_vec(py, a.rank),
        PyArray1::from_vec(py, a.yaw),
        PyArray1::from_vec(py, a.scale),
        PyArray1::from_vec(py, a.region),
        PyArray1::from_vec(py, a.nz),
    )))
}
