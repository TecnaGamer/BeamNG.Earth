//! Position correction in descending order of trust. Preserve observable host
//! calls, including keywords, since offline credit refreshes cannot do I/O
//! beyond reading or seeding the local cache.
use super::{desc, fix, replaced, stock, unpack};
use crate::dm::Dm;
use numpy::{PyArray2, PyArrayMethods};
use pyo3::{
    intern,
    prelude::*,
    types::{PyBool, PyDict, PyFloat, PyInt, PySlice, PyString, PyTuple},
};
type Obj<'py> = Bound<'py, PyAny>;

#[pyfunction]
fn threed_credit_position<'py>(
    host: &Obj<'py>,
    path: &Obj<'py>,
    cache_dir: &Obj<'py>,
    model_id: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    // Even an override requires a complete metadata file.
    super::fix::read_json(host, path)?;
    let py = host.py();
    let position = replaced(
        host,
        &stock(host)?,
        intern!(py, "model_position"),
        super::MODEL,
    )?;
    let id = py.get_type::<PyInt>().call1((model_id,))?;
    let Some(position) = position else {
        let iface = py.None().into_bound(py);
        let timeout = PyFloat::new(py, 30.0).into_any();
        let offline = PyBool::new(py, true).to_owned().into_any();
        let (lat, lon, ..) =
            threed_model_position(host, &id, cache_dir, &iface, &timeout, &offline)?;
        return Ok((lat, lon).into_pyobject(py)?.into_any());
    };
    let opts = PyDict::new(py);
    opts.set_item(intern!(py, "offline"), true)?;
    let result = position.call((id, cache_dir), Some(&opts))?;
    result.get_item(py.get_type::<PySlice>().call1((2,))?)
}

#[pyfunction]
fn threed_model_position<'py>(
    host: &Obj<'py>,
    model_id: &Obj<'py>,
    cache_dir: &Obj<'py>,
    iface: &Obj<'py>,
    timeout: &Obj<'py>,
    offline: &Obj<'py>,
) -> PyResult<(Obj<'py>, Obj<'py>, bool, Bound<'py, PyString>)> {
    let py = host.py();
    let own = stock(host)?;
    let manual = match replaced(
        host,
        &own,
        intern!(py, "position_override"),
        super::OVERRIDE,
    )? {
        Some(f) => f.call1((model_id,))?,
        None => fix::threed_position_override(host, model_id)?,
    };
    if !manual.is_none() {
        let [lat, lon, _] = unpack(&manual)?;
        return Ok((lat, lon, true, intern!(py, "override").clone()));
    }
    let fixed = match replaced(host, &own, intern!(py, "position_fix"), super::FIX)? {
        Some(f) => f.call1((model_id,))?,
        None => fix::fixed(host, &own, model_id)?,
    };
    if !fixed.is_none() {
        let [lat, lon] = unpack(&fixed)?;
        return Ok((lat, lon, true, intern!(py, "fix").clone()));
    }
    let opts = PyDict::new(py);
    opts.set_item(intern!(py, "iface"), iface)?;
    opts.set_item(intern!(py, "timeout"), timeout)?;
    let info = host
        .get_item(intern!(py, "model_info"))?
        .call((model_id, cache_dir), Some(&opts))?;
    let float = |v: Obj<'py>| {
        if v.is_exact_instance_of::<PyFloat>() {
            return Ok(v);
        }
        py.get_type::<PyFloat>().call1((v,))
    };
    let lat = float(info.get_item(intern!(py, "lat"))?)?;
    let lon = float(info.get_item(intern!(py, "lon"))?)?;
    let polygon = match replaced(
        host,
        &own,
        intern!(py, "osm_polygon_position"),
        super::POLYGON,
    )? {
        Some(f) => {
            opts.set_item(intern!(py, "offline"), offline)?;
            let point = f.call((&lat, &lon, model_id, cache_dir), Some(&opts))?;
            if point.is_none() {
                None
            } else {
                let [plat, plon] = unpack(&point)?;
                Some((plat, plon))
            }
        }
        None => threed_osm_polygon_position(
            host, &lat, &lon, model_id, cache_dir, iface, timeout, offline,
        )?,
    };
    if let Some((plat, plon)) = polygon {
        host.get_item(intern!(py, "log"))?.call_method1(
            intern!(py, "info"),
            (
                "3dmr model %s: positioned by its tagged OSM way (api point was %.5f,%.5f)",
                model_id,
                &lat,
                &lon,
            ),
        )?;
        return Ok((plat, plon, true, intern!(py, "osm").clone()));
    }
    let desc = match replaced(host, &own, intern!(py, "desc_position"), super::DESC)? {
        Some(f) => f.call1((info,))?,
        None => desc::threed_desc_position(host, &info)?,
    };
    if !desc.is_none() {
        let [dlat, dlon] = unpack(&desc)?;
        let dist = match replaced(host, &own, intern!(py, "_latlon_dist_m"), super::DISTANCE)? {
            Some(f) => f.call1((&lat, &lon, &dlat, &dlon))?,
            None => desc::threed_latlon_dist_m(host, &lat, &lon, &dlat, &dlon)?,
        };
        if dist.gt(host.get_item(intern!(py, "POSITION_CORRECT_M"))?)? {
            host.get_item(intern!(py,"log"))?.call_method1(intern!(py,"warning"),("3dmr model %s: desc coords %.5f,%.5f are %.0f m from the api point %.5f,%.5f - using the desc ones",model_id,&dlat,&dlon,dist,&lat,&lon))?;
            return Ok((dlat, dlon, true, intern!(py, "desc").clone()));
        }
    }
    Ok((lat, lon, false, intern!(py, "api").clone()))
}

// The corrected point for a plain ring in reach of finite coordinates. None
// leaves other types, hooks, warnings and a refused ring to the calls below.
fn near_centroid(
    host: &Obj<'_>,
    lat: &Obj<'_>,
    lon: &Obj<'_>,
    ring: &Obj<'_>,
) -> PyResult<Option<(f64, f64)>> {
    let py = host.py();
    let gate = host.get_item(intern!(py, "OSM_POLYGON_GATE_M"))?;
    let (Ok(lat), Ok(lon), Ok(gate), Ok(ring)) = (
        lat.cast_exact::<PyFloat>(),
        lon.cast_exact::<PyFloat>(),
        gate.cast_exact::<PyFloat>(),
        ring.cast_exact::<PyArray2<f64>>(),
    ) else {
        return Ok(None);
    };
    let refs = host.get_item(intern!(py, "_position_refs"))?;
    let math = host.get_item(intern!(py, "math"))?;
    let cos = host
        .get_item(intern!(py, "dmath"))?
        .getattr(intern!(py, "cos"))?;
    if !math.getattr(intern!(py, "radians"))?.is(&refs.get_item(1)?)
        || !cos.is(&refs.get_item(2)?)
        || !math.getattr(intern!(py, "hypot"))?.is(&refs.get_item(3)?)
    {
        return Ok(None);
    }
    let view = ring.readonly();
    let view = view.as_array();
    if view.ncols() < 2 {
        return Ok(None);
    }
    let mean = |axis| {
        let column = crate::dmmatmul::collected(view.column(axis).iter().copied())?;
        // NumPy's reduction adds the pairwise sum to the additive identity.
        PyResult::Ok((0. + crate::levels::np_pairwise(&column)) / column.len() as f64)
    };
    let (east, north) = (mean(0)?, mean(1)?);
    let (lat, lon) = (lat.value(), lon.value());
    let dist = crate::py_hypot(east, north);
    if !lat.is_finite() || !lon.is_finite() || !(dist <= gate.value()) {
        return Ok(None);
    }
    let width = 111320.0 * (lat * (std::f64::consts::PI / 180.)).dcos();
    if width == 0. {
        return Ok(None);
    }
    Ok(Some((lat + north / 111132.0, lon + east / width)))
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn threed_osm_polygon_position<'py>(
    host: &Obj<'py>,
    lat: &Obj<'py>,
    lon: &Obj<'py>,
    model_id: &Obj<'py>,
    cache_dir: &Obj<'py>,
    iface: &Obj<'py>,
    timeout: &Obj<'py>,
    offline: &Obj<'py>,
) -> PyResult<Option<(Obj<'py>, Obj<'py>)>> {
    let py = host.py();
    let env = host
        .get_item(intern!(py, "os"))?
        .getattr(intern!(py, "environ"))?;
    if env
        .call_method1(
            intern!(py, "get"),
            (host.get_item(intern!(py, "NO_REPOSITION_ENV"))?,),
        )?
        .is_truthy()?
    {
        return Ok(None);
    }
    let opts = PyDict::new(py);
    opts.set_item(intern!(py, "offline"), offline)?;
    let cached = host
        .get_item(intern!(py, "_osm_ring_cached"))?
        .call((lat, lon, model_id, cache_dir, iface, timeout), Some(&opts))?;
    let [ring, tagged] = unpack(&cached)?;
    if ring.is_none() || !tagged.is_truthy()? || ring.len()? < 3 {
        return Ok(None);
    }
    // Retain NumPy's exact reduction order on non-contiguous column views.
    if let Some((clat, clon)) = near_centroid(host, lat, lon, &ring)? {
        let clat = PyFloat::new(py, clat).into_any();
        let clon = PyFloat::new(py, clon).into_any();
        host.get_item(intern!(py, "_seed_ring_cache"))?
            .call1((cache_dir, &clat, &clon, ring, tagged))?;
        return Ok(Some((clat, clon)));
    }
    let all = py.get_type::<PySlice>().call1((py.None(),))?;
    let mean = |axis: i32| -> PyResult<Obj<'py>> {
        let v = ring
            .get_item((&all, axis))?
            .call_method0(intern!(py, "mean"))?;
        py.get_type::<PyFloat>().call1((v,))
    };
    let east = mean(0)?;
    let north = mean(1)?;
    let math = host.get_item(intern!(py, "math"))?;
    let dist = math.call_method1(intern!(py, "hypot"), (&east, &north))?;
    if dist.gt(host.get_item(intern!(py, "OSM_POLYGON_GATE_M"))?)? {
        host.get_item(intern!(py,"log"))?.call_method1(intern!(py,"warning"),("3dmr model %s: tagged OSM way centroid is %.0f m from the api point - not trusted, ignored",model_id,dist))?;
        return Ok(None);
    }
    let cos = host
        .get_item(intern!(py, "dmath"))?
        .getattr(intern!(py, "cos"))?;
    let scale = cos.call1((math.call_method1(intern!(py, "radians"), (lat,))?,))?;
    let clat = lat.add(north.div(111132.0)?)?;
    let clon = lon.add(east.div(PyFloat::new(py, 111320.0).mul(scale)?)?)?;
    host.get_item(intern!(py, "_seed_ring_cache"))?
        .call1((cache_dir, &clat, &clon, ring, tagged))?;
    Ok(Some((clat, clon)))
}
pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(threed_credit_position, m)?)?;
    m.add_function(wrap_pyfunction!(threed_model_position, m)?)?;
    m.add_function(wrap_pyfunction!(threed_osm_polygon_position, m)?)
}
