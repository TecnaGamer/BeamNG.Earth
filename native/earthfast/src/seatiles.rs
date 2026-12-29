//! WaterBlock sampling batches. The Python frame and cache-backed map
//! providers remain callbacks, with one request per size and depth.
mod core;
use self::core::{Lake, Plan, Point, Sea, Square};
use crate::py_hypot;
use numpy::{AllowTypeChange, IntoPyArray, PyArrayLike2, PyArrayLikeDyn};
use pyo3::{exceptions::PyValueError, prelude::*};

type Tile = (String, f64, f64, f64, f64, f64, f64);
type Output = (usize, f64, bool); // tile limit, Earth radius, batch ENU projection
type Area = (f64, f64, f64, f64);
type SeaConfig = (usize, (usize, usize), f64, f64, f64, f64, f64, f64, f64);
type LakeConfig = (usize, f64, f64, f64, f64, f64, f64);

fn invalid() -> PyErr {
    PyValueError::new_err("invalid water tile dimensions or sample count")
}

fn roots(player: Point, area: Area) -> PyResult<(Point, Vec<Square>)> {
    let (radius, snap, size, split) = area;
    if !(snap > 0. && size > 0.)
        || ![player.0, player.1, radius, snap, size, split]
            .iter()
            .all(|v| v.is_finite())
    {
        return Err(invalid());
    }
    let origin = core::center(player, snap);
    if !origin.0.is_finite()
        || !origin.1.is_finite()
        || (radius / size).abs() > (isize::MAX as f64).sqrt()
    {
        return Err(invalid());
    }
    Ok((
        origin,
        core::leaves(origin, radius, size, snap, split, py_hypot),
    ))
}

#[pyfunction]
fn sea_square_of(player: Point, step: f64) -> PyResult<(i64, i64)> {
    let (x, y) = (player.0 / step, player.1 / step);
    if !(x.is_finite() && y.is_finite()) {
        return Err(invalid());
    }
    Ok((x.floor() as i64, y.floor() as i64))
}

#[pyfunction]
fn sea_square_distance(player: Point, tile: (f64, f64, f64)) -> f64 {
    Square(tile.0, tile.1, tile.2).distance(player, py_hypot)
}

#[pyfunction]
fn sea_squares(player: Point, area: Area) -> PyResult<Vec<(f64, f64, f64)>> {
    Ok(roots(player, area)?
        .1
        .into_iter()
        .map(|Square(x, y, s)| (x, y, s))
        .collect())
}

fn coords<'py>(
    py: Python<'py>,
    frame: &Bound<'py, PyAny>,
    tiles: &[Square],
    n: usize,
) -> PyResult<(Bound<'py, PyAny>, Bound<'py, PyAny>)> {
    let (x, y) = py.detach(|| core::samples(tiles, n)).ok_or_else(invalid)?;
    let ll = frame.call_method1(
        "enu_to_geodetic",
        (x.into_pyarray(py), y.into_pyarray(py), 0.),
    )?;
    Ok((ll.get_item(0)?, ll.get_item(1)?))
}

fn values<'py, T: numpy::Element + Copy + for<'a> FromPyObject<'a, 'py> + 'py>(
    result: &Bound<'py, PyAny>,
    count: usize,
) -> PyResult<Vec<T>> {
    let a = result.extract::<PyArrayLikeDyn<'_, T, AllowTypeChange>>()?;
    let v = a.as_array();
    if v.len() != count {
        return Err(invalid());
    }
    Ok(v.iter().copied().collect())
}

/// Standard ENU samples are immutable in the frame. Preserve a separate
/// copy before the provider receives its writable arrays. Compact in
/// place for the second query instead of projecting every wet tile twice.
struct Projection(Vec<f64>, Vec<f64>);

impl Projection {
    fn save(lat: &Bound<'_, PyAny>, lon: &Bound<'_, PyAny>, count: usize) -> PyResult<Self> {
        Ok(Self(values(lat, count)?, values(lon, count)?))
    }

    fn select<'py>(
        self,
        py: Python<'py>,
        indices: &[usize],
        stride: usize,
    ) -> (Bound<'py, PyAny>, Bound<'py, PyAny>) {
        let compact = |mut v: Vec<f64>| {
            for (dest, &src) in indices.iter().enumerate() {
                if src != dest {
                    v.copy_within(src * stride..(src + 1) * stride, dest * stride);
                }
            }
            v.truncate(indices.len() * stride);
            v.into_pyarray(py).into_any()
        };
        (compact(self.0), compact(self.1))
    }
}

/// One batched projection of retained tile centres. Only the z coordinate
/// comes from the frame. The sphere's tilt and water slope are local.
fn finish(
    py: Python<'_>,
    frame: &Bound<'_, PyAny>,
    plan: Plan,
    origin: Point,
    output: Output,
    lake: bool,
) -> PyResult<Vec<Tile>> {
    let (limit, radius, batch) = output;
    let rows: Vec<_> = plan
        .nearest(origin, limit, py_hypot)
        .into_iter()
        .map(|(q, p)| core::surface(q, p, lake, radius))
        .collect();
    if rows.is_empty() {
        return Ok(Vec::new());
    }
    let z = if batch {
        let axis = |get: fn(&core::Surface) -> f64| {
            rows.iter().map(get).collect::<Vec<_>>().into_pyarray(py)
        };
        let ll = frame.call_method1("enu_to_geodetic", (axis(|r| r.x), axis(|r| r.y), 0.))?;
        let enu = frame.call_method1(
            "geodetic_to_enu",
            (ll.get_item(0)?, ll.get_item(1)?, axis(|r| r.level)),
        )?;
        values::<f64>(&enu.get_item(2)?, rows.len())?
    } else {
        // A custom frame may accept only scalar calls for the reverse transform.
        rows.iter()
            .map(|r| {
                let ll = frame.call_method1("enu_to_geodetic", (r.x, r.y, 0.))?;
                frame
                    .call_method1(
                        "geodetic_to_enu",
                        (ll.get_item(0)?, ll.get_item(1)?, r.level),
                    )?
                    .get_item(2)?
                    .extract::<f64>()
            })
            .collect::<PyResult<Vec<_>>>()?
    };
    Ok(rows
        .into_iter()
        .zip(z)
        .map(|(r, h)| (r.key, r.x, r.y, h, r.size, r.nx, r.ny))
        .collect())
}

fn roads(source: &Bound<'_, PyAny>) -> PyResult<Vec<Point>> {
    let a = if source.is_callable() {
        source.call0()?
    } else {
        source.clone()
    };
    if a.is_none() {
        return Ok(Vec::new());
    }
    let pts = a.extract::<PyArrayLike2<'_, f64, AllowTypeChange>>()?;
    let v = pts.as_array();
    if v.ncols() != 2 {
        return Err(invalid());
    }
    Ok(v.rows().into_iter().map(|row| (row[0], row[1])).collect())
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn sea_plan<'py>(
    py: Python<'py>,
    frame: &Bound<'py, PyAny>,
    player: Point,
    area: Area,
    config: SeaConfig,
    output: Output,
    sea_at: &Bound<'py, PyAny>,
    ground_at: &Bound<'py, PyAny>,
    low_roads: &Bound<'py, PyAny>,
) -> PyResult<Vec<Tile>> {
    let (
        samples,
        (min_samples, max_samples),
        near,
        far,
        poly_max,
        flood_share,
        floor,
        floor_k,
        mut low_floor,
    ) = config;
    if min_samples == 0 || min_samples > max_samples || samples == 0 || !(floor > 0.) {
        return Err(invalid());
    }
    let sea = Sea {
        samples,
        min_samples,
        max_samples,
        near,
        far,
        poly_max,
        flood_share,
        floor,
        floor_k,
    };
    // Only road splits can generate children below the ordinary flood
    // floor. Their dry land must not trigger further flood refinement.
    let dry = Sea {
        flood_share: 1.0,
        ..sea
    };
    let mut points = None;
    loop {
        let mut children = false;
        let mut plan = Plan {
            todo: roots(player, area)?.1,
            kept: Vec::new(),
        };
        while !plan.todo.is_empty() {
            let mut batches = std::mem::take(&mut plan.todo);
            batches.sort_by(|a, b| a.2.total_cmp(&b.2));
            for group in batches.chunk_by(|a, b| a.2 == b.2) {
                let size = group[0].2;
                let (lat, lon) = coords(py, frame, group, sea.samples)?;
                let stride = sea.samples * sea.samples;
                let n = sea.split_samples(size);
                let saved = if output.2 && n == sea.samples && !ground_at.is_none() {
                    Some(Projection::save(&lat, &lon, group.len() * stride)?)
                } else {
                    None
                };
                let wet = values::<bool>(&sea_at.call1((lat, lon, size))?, group.len() * stride)?;
                let indices: Vec<_> = wet
                    .chunks_exact(stride)
                    .enumerate()
                    .filter_map(|(i, w)| w.contains(&true).then_some(i))
                    .collect();
                let tiles: Vec<_> = indices.iter().map(|&i| group[i]).collect();
                if tiles.is_empty() {
                    continue;
                }
                if ground_at.is_none() {
                    plan.kept
                        .extend(tiles.into_iter().map(|t| (t, (0., 0., 0.))));
                    continue;
                }
                let (lat, lon) = match saved {
                    Some(p) => p.select(py, &indices, stride),
                    None => coords(py, frame, &tiles, n)?,
                };
                let count = tiles.len() * n * n;
                let wet = values::<bool>(&sea_at.call1((&lat, &lon, size))?, count)?;
                let ground = values::<f64>(&ground_at.call1((lat, lon, size))?, count)?;
                for ((t, w), z) in tiles
                    .into_iter()
                    .zip(wet.chunks_exact(n * n))
                    .zip(ground.chunks_exact(n * n))
                {
                    let policy = if children && size < floor { &dry } else { &sea };
                    let action = policy.classify(
                        t,
                        t.distance(player, py_hypot),
                        w,
                        z,
                        || -> PyResult<_> {
                            if points.is_none() {
                                points = Some(roads(low_roads)?);
                            }
                            Ok((points.as_deref().unwrap_or_default(), low_floor))
                        },
                    )?;
                    plan.apply(t, action);
                }
            }
            children = true;
        }
        if plan.kept.len() > output.0 && low_floor < floor {
            let retry = match &points {
                Some(rows) => !rows.is_empty(),
                None => !low_roads.is_callable() && !low_roads.is_none() && low_roads.len()? != 0,
            };
            if retry {
                low_floor = floor;
                continue;
            }
        }
        return finish(py, frame, plan, player, output, false);
    }
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn lake_plan<'py>(
    py: Python<'py>,
    frame: &Bound<'py, PyAny>,
    player: Point,
    area: Area,
    config: LakeConfig,
    output: Output,
    lake_at: &Bound<'py, PyAny>,
    ground_at: &Bound<'py, PyAny>,
) -> PyResult<Vec<Tile>> {
    let (samples, min, floor, flood, flood_share, tol, rank_tol) = config;
    if samples == 0 || !(floor > 0.) {
        return Err(invalid());
    }
    let lake = Lake {
        samples,
        min,
        floor,
        flood,
        flood_share,
        tol,
        rank_tol,
    };
    let (origin, todo) = roots(player, area)?;
    let mut plan = Plan {
        todo,
        kept: Vec::new(),
    };
    while !plan.todo.is_empty() && plan.todo[0].2 >= floor {
        let todo = std::mem::take(&mut plan.todo);
        let (lat, lon) = coords(py, frame, &todo, samples)?;
        let stride = samples * samples;
        let saved = if output.2 {
            Some(Projection::save(&lat, &lon, todo.len() * stride)?)
        } else {
            None
        };
        let mut indices = Vec::new();
        let levels = values::<f64>(&lake_at.call1((lat, lon))?, todo.len() * stride)?;
        let mut tiles = Vec::new();
        let mut water = Vec::new();
        for (i, (t, l)) in todo
            .into_iter()
            .zip(levels.chunks_exact(stride))
            .enumerate()
        {
            if l.iter().any(|z| z.is_finite()) {
                tiles.push(t);
                water.push(l);
                indices.push(i);
            }
        }
        if tiles.is_empty() {
            break;
        }
        let (lat, lon) = match saved {
            Some(p) => p.select(py, &indices, stride),
            None => coords(py, frame, &tiles, samples)?,
        };
        let ground = values::<f64>(&ground_at.call1((lat, lon))?, tiles.len() * stride)?;
        py.detach(|| {
            let offsets = lake.offsets(tiles[0].2);
            for ((t, l), z) in tiles
                .into_iter()
                .zip(water)
                .zip(ground.chunks_exact(stride))
            {
                plan.apply(t, lake.classify(t.2, &offsets, l, z, crate::dm::lstsq));
            }
        });
    }
    finish(py, frame, plan, origin, output, true)
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("SEA_TILES_ABI", 2)?;
    m.add_function(wrap_pyfunction!(sea_square_of, m)?)?;
    m.add_function(wrap_pyfunction!(sea_square_distance, m)?)?;
    m.add_function(wrap_pyfunction!(sea_squares, m)?)?;
    m.add_function(wrap_pyfunction!(sea_plan, m)?)?;
    m.add_function(wrap_pyfunction!(lake_plan, m)?)
}
