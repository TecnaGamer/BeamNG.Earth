//! Coordinates in an osmgo.org description and their offset from the API point.
use crate::dm::Dm;
use pyo3::exceptions::PyValueError;
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFloat, PyString};

type Obj<'py> = Bound<'py, PyAny>;

// Match the original expression's greedy runs of digits and dots before
// converting either field. A malformed first match still masks later links.
fn number(text: &str) -> Option<(&str, &str)> {
    let sign = usize::from(text.starts_with('-'));
    let end = text.as_bytes()[sign..]
        .iter()
        .take_while(|b| b.is_ascii_digit() || **b == b'.')
        .count();
    (end != 0).then(|| text.split_at(sign + end))
}

fn coords(text: &str) -> Option<(f64, f64)> {
    for (start, _) in text.match_indices("lat=") {
        let Some((lat, tail)) = number(&text[start + 4..]) else {
            continue;
        };
        let Some((lon, _)) = tail.strip_prefix("&lon=").and_then(number) else {
            continue;
        };
        return Some((lat.parse().ok()?, lon.parse().ok()?));
    }
    None
}

fn distance(lat1: f64, lon1: f64, lat2: f64, lon2: f64) -> f64 {
    let angle = ((lat1 + lat2) / 2.) * (std::f64::consts::PI / 180.);
    let de = (lon2 - lon1) * 111320. * angle.dcos();
    let dn = (lat2 - lat1) * 111132.;
    crate::py_hypot(de, dn)
}

#[pyfunction]
pub(super) fn threed_desc_position<'py>(host: &Obj<'py>, info: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = host.py();
    let desc = if let Ok(dict) = info.cast_exact::<PyDict>() {
        let Some(value) = dict.get_item(intern!(py, "desc"))? else {
            return Ok(py.None().into_bound(py));
        };
        value
    } else if info.is_instance(&py.get_type::<PyDict>())? {
        info.call_method1(intern!(py, "get"), (intern!(py, "desc"),))?
    } else {
        return Ok(py.None().into_bound(py));
    };
    if !desc.is_truthy()? {
        return Ok(py.None().into_bound(py));
    }
    let pattern = host.get_item(intern!(py, "_DESC_LATLON_RE"))?;
    if pattern.is(&host.get_item(intern!(py, "_position_refs"))?.get_item(0)?) {
        if let Ok(s) = desc.cast_exact::<PyString>() {
            if let Ok(text) = s.to_str() {
                if text.is_ascii() {
                    return Ok(coords(text).into_pyobject(py)?.into_any());
                }
            }
        }
    }
    // Non-ASCII decimal digits follow the host Unicode tables. Keep the
    // original group/conversion order for custom matches and failures.
    let m = pattern.call_method1("search", (desc,))?;
    if !m.is_truthy()? {
        return Ok(py.None().into_bound(py));
    }
    let field = |i: i32| {
        py.get_type::<PyFloat>()
            .call1((m.call_method1("group", (i,))?,))
    };
    let pair = || -> PyResult<_> { Ok((field(1)?, field(2)?).into_pyobject(py)?.into_any()) };
    match pair() {
        Err(e) if e.is_instance_of::<PyValueError>(py) => Ok(py.None().into_bound(py)),
        v => v,
    }
}

#[pyfunction]
pub(super) fn threed_latlon_dist_m<'py>(
    host: &Obj<'py>,
    lat1: &Obj<'py>,
    lon1: &Obj<'py>,
    lat2: &Obj<'py>,
    lon2: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = host.py();
    let cos = host
        .get_item(intern!(py, "dmath"))?
        .getattr(intern!(py, "cos"))?;
    let math = host.get_item(intern!(py, "math"))?;
    let radians = math.getattr(intern!(py, "radians"))?;
    if [lat1, lon1, lat2, lon2]
        .iter()
        .all(|x| x.is_exact_instance_of::<PyFloat>())
    {
        let refs = host.get_item(intern!(py, "_position_refs"))?;
        if radians.is(&refs.get_item(1)?)
            && cos.is(&refs.get_item(2)?)
            && math.getattr(intern!(py, "hypot"))?.is(&refs.get_item(3)?)
        {
            let d = distance(
                lat1.extract()?,
                lon1.extract()?,
                lat2.extract()?,
                lon2.extract()?,
            );
            return Ok(PyFloat::new(host.py(), d).into_any());
        }
    }
    // Non-builtins can overload every operator, including either subtraction.
    let mid = lat1.add(lat2)?.div(2.0)?;
    let coslat = cos.call1((radians.call1((mid,))?,))?;
    let de = lon2.sub(lon1)?.mul(111320.)?.mul(coslat)?;
    let dn = lat2.sub(lat1)?.mul(111132.)?;
    host.get_item(intern!(py, "math"))?
        .call_method1("hypot", (de, dn))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(threed_desc_position, m)?)?;
    m.add_function(wrap_pyfunction!(threed_latlon_dist_m, m)?)
}
