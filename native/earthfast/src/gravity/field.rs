//! Project spherical gradients into the local east, north and up frame.
use super::wgs84::OMEGA;
use pyo3::{
    exceptions::PyZeroDivisionError,
    prelude::*,
    types::{PyDict, PyFloat},
};

const ARC_SECONDS: f64 = 180. / std::f64::consts::PI * 3600.;

type Vector = [f64; 3];
struct Gradients {
    normal: Vector,
    disturbance: Vector,
    rotation: [Vector; 3],
}

impl Gradients {
    fn new(lat: f64, r: f64, t: f64, u: f64, zonal: [f64; 2], potential: Vector) -> Self {
        let [ur, uphi] = zonal;
        let [dr, dphi, dlam] = potential;
        let centrifugal = OMEGA * OMEGA * r * u;
        let normal = [0., uphi / r - centrifugal * t, ur + centrifugal * u];
        let disturbance = [dlam / (r * u), dphi / r, dr];
        let delta = lat.to_radians() - libm::atan2(t, u);
        let (c, s) = (libm::cos(delta), libm::sin(delta));
        Self {
            normal,
            disturbance,
            rotation: [[1., 0., 0.], [0., c, -s], [0., s, c]],
        }
    }
    fn project(&self) -> (Vector, Vector) {
        // Match dnp.matmul for k=3, including the signs of zero products.
        let rotate = |[e, n, r]: Vector| self.rotation.map(|[x, y, z]| x * e + y * n + z * r);
        let total = std::array::from_fn(|i| self.normal[i] + self.disturbance[i]);
        (rotate(total), rotate(self.disturbance))
    }
}

fn magnitude(v: Vector) -> f64 {
    (v[0] * v[0] + v[1] * v[1] + v[2] * v[2]).sqrt()
}

fn ordinary(x: f64) -> bool {
    x == 0. || (1e-140..=1e140).contains(&x.abs())
}

fn gravity_components(py: Python<'_>, a: &Gradients) -> PyResult<(Vector, Vector, f64)> {
    let (v, d) = a.project();
    if v.into_iter().all(ordinary) && d.into_iter().all(f64::is_finite) {
        return Ok((v, d, magnitude(v)));
    }
    // The NumPy caller can trap overflow, underflow or invalid operations.
    // Only exceptional vectors need to re-enter its floating-point context.
    let np = py.import("numpy")?;
    let array = np.getattr("array")?;
    let normal = array.call1((a.normal,))?;
    let disturbance = array.call1((a.disturbance,))?;
    let rot = array.call1((a.rotation,))?;
    let math = py.import("dnp")?;
    let product = math.getattr("matmul")?;
    let v = product.call1((&rot, normal.add(&disturbance)?))?;
    let d = product.call1((&rot, disturbance))?;
    Ok((
        v.extract()?,
        d.extract()?,
        math.call_method1("norm", (v,))?.extract()?,
    ))
}

fn deflection(py: Python<'_>, component: f64, normal: f64) -> PyResult<f64> {
    if ordinary(component) && ordinary(normal) && normal != 0.0 {
        return Ok(-component / normal * ARC_SECONDS);
    }
    py.import("numpy")?
        .call_method1("float64", (-component,))?
        .div(normal)?
        .mul(ARC_SECONDS)?
        .extract()
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn gravity_field<'py>(
    lat: f64,
    h: &Bound<'py, PyAny>,
    r: f64,
    t: f64,
    u: f64,
    pot: &Bound<'py, PyAny>,
    ur: f64,
    uphi: f64,
    geoid: f64,
    normal_at: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, pyo3::types::PyTuple>> {
    let py = h.py();
    if r == 0. {
        return Err(PyZeroDivisionError::new_err("float division by zero"));
    }
    let dlam = pot.get_item("dT_dlam")?.extract()?;
    if r * u == 0. {
        return Err(PyZeroDivisionError::new_err("float division by zero"));
    }
    let dphi = pot.get_item("dT_dphi")?.extract()?;
    let dr = pot.get_item("dT_dr")?.extract()?;
    let a = Gradients::new(lat, r, t, u, [ur, uphi], [dr, dphi, dlam]);
    let ([east, north, up], d, g) = gravity_components(py, &a)?;
    let normal = normal_at.call1((lat, h))?.extract::<f64>()?;
    let anomaly = -dr - 2. * pot.get_item("T")?.extract::<f64>()? / r;
    let xi = deflection(py, d[1], normal)?;
    let eta = deflection(py, d[0], normal)?;
    let height = py.get_type::<PyFloat>().call1((h,))?;
    (
        g,
        east,
        north,
        up,
        normal,
        g - normal,
        anomaly,
        xi,
        eta,
        geoid,
        height,
    )
        .into_pyobject(py)
}

#[pyfunction]
fn gravity_potential<'py>(
    pot: &Bound<'py, PyAny>,
    r: f64,
    t: f64,
    u: f64,
) -> PyResult<Bound<'py, PyDict>> {
    let d = pot
        .py()
        .get_type::<PyDict>()
        .call1((pot,))?
        .cast_into::<PyDict>()?;
    d.set_item("r", r)?;
    d.set_item("t", t)?;
    d.set_item("u", u)?;
    Ok(d)
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("GRAVITY_FIELD_ABI", 1)?;
    m.add_function(wrap_pyfunction!(gravity_field, m)?)?;
    m.add_function(wrap_pyfunction!(gravity_potential, m)?)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn equatorial_projection() {
        let g = Gradients::new(0., 2., 0., 1., [-20., 8.], [-2., 6., 8.]);
        let (total, delta) = g.project();
        assert_eq!(delta, [4., 3., -2.]);
        assert_eq!(total, [4., 7., -20. + OMEGA * OMEGA * 2. - 2.]);
        assert_eq!(magnitude([0., 3., -4.]), 5.);
    }
}
