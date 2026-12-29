//! NumPy adapters for regional vegetation. Configuration is bound once,
//! while Koppen and elevation samples use the active cell's callbacks.
mod core;
use core::{Bounds, Climate, NewZealand};
use numpy::{IntoPyArray, PyArray1, PyReadonlyArray1};
use pyo3::{exceptions::PyValueError, prelude::*};

type Input<'py, T> = PyReadonlyArray1<'py, T>;
type Array<'py, T> = Bound<'py, PyArray1<T>>;

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("VEG_REGIONS_ABI", 2)?;
    m.add_class::<VegRegions>()
}

#[pyclass(frozen, module = "earthfast")]
struct VegRegions {
    climate: Climate,
    nz: NewZealand,
}

fn check(len: usize, expected: usize) -> PyResult<()> {
    if len != expected {
        return Err(PyValueError::new_err(
            "regional vegetation column lengths differ",
        ));
    }
    Ok(())
}

#[pymethods]
impl VegRegions {
    #[new]
    #[allow(clippy::too_many_arguments)]
    fn new(
        boxes: [Bounds; 4],
        med_classes: Vec<u8>,
        desert_classes: Vec<u8>,
        zones: [u8; 3],
        groups: [u8; 6],
        trees: [u8; 4],
        shrubs: [u8; 2],
        built: u8,
        latitudes: [f64; 5],
        mix: [[f64; 4]; 5],
        north_south: [f64; 2],
        town: [f64; 2],
        palm_limit: f64,
    ) -> Self {
        let [med, river, desert, bounds] = boxes;
        Self {
            climate: Climate {
                med,
                river,
                desert,
                med_classes,
                desert_classes,
                zones,
            },
            nz: NewZealand {
                bounds,
                groups,
                trees,
                shrubs,
                built,
                latitudes,
                mix,
                north_south,
                town,
                palm_limit,
            },
        }
    }

    fn near_nz(&self, lat: Input<'_, f64>, lon: Input<'_, f64>) -> PyResult<bool> {
        let (lat, lon) = (lat.as_slice()?, lon.as_slice()?);
        check(lat.len(), lon.len())?;
        Ok(lat
            .iter()
            .zip(lon)
            .any(|(&a, &b)| core::inside(self.nz.bounds, a, b)))
    }

    fn conifers<'py>(
        &self,
        py: Python<'py>,
        lat: Input<'py, f64>,
        lon: Input<'py, f64>,
    ) -> PyResult<Array<'py, f64>> {
        let (lat, lon) = (lat.as_slice()?, lon.as_slice()?);
        check(lat.len(), lon.len())?;
        let shares = py.detach(|| {
            lat.iter()
                .zip(lon)
                .map(|(&a, &b)| core::conifer_share(a, b))
                .collect::<Vec<_>>()
        });
        Ok(shares.into_pyarray(py))
    }

    fn mapped_conifers<'py>(
        &self,
        py: Python<'py>,
        regional: Input<'py, f64>,
        evergreen: Input<'py, f64>,
    ) -> PyResult<Array<'py, f64>> {
        let (a, b) = (regional.as_slice()?, evergreen.as_slice()?);
        check(a.len(), b.len())?;
        // Keep the regional value where forest maps have no coverage.
        let result = py.detach(|| {
            a.iter()
                .zip(b)
                .map(|(&share, &mapped)| {
                    if mapped.is_nan() {
                        share
                    } else {
                        share.min((1.5 * mapped).max(0.04))
                    }
                })
                .collect::<Vec<_>>()
        });
        Ok(result.into_pyarray(py))
    }

    fn zones<'py>(
        &self,
        py: Python<'py>,
        lat: Input<'py, f64>,
        lon: Input<'py, f64>,
        river: Option<Input<'py, bool>>,
        med_only: bool,
        sample: &Bound<'py, PyAny>,
    ) -> PyResult<Array<'py, u8>> {
        let (lat, lon) = (lat.as_slice()?, lon.as_slice()?);
        check(lat.len(), lon.len())?;
        let river = river.as_ref().map(|r| r.as_slice()).transpose()?;
        if let Some(r) = river {
            check(r.len(), lat.len())?
        }
        let result = self
            .climate
            .classify(lat, lon, river, med_only, |a, b| -> PyResult<_> {
                let n = a.len();
                let raw = sample.call1((a.into_pyarray(py), b.into_pyarray(py)))?;
                let codes = raw.extract::<Input<'_, i64>>()?;
                let codes = codes.as_slice()?;
                check(codes.len(), n)?;
                Ok(codes
                    .iter()
                    .map(|&c| u8::try_from(c).unwrap_or(0))
                    .collect())
            })?;
        Ok(result.into_pyarray(py))
    }

    #[allow(clippy::too_many_arguments)]
    fn nz_groups<'py>(
        &self,
        py: Python<'py>,
        groups: Input<'py, u8>,
        lat: Input<'py, f64>,
        lon: Input<'py, f64>,
        cover: Input<'py, u8>,
        u: Input<'py, f64>,
        town_u: Input<'py, f64>,
        leaf: Option<Input<'py, bool>>,
        elevation: Option<&Bound<'py, PyAny>>,
    ) -> PyResult<Array<'py, u8>> {
        let (groups, lat, lon) = (groups.as_slice()?, lat.as_slice()?, lon.as_slice()?);
        let (cover, u, town_u) = (cover.as_slice()?, u.as_slice()?, town_u.as_slice()?);
        let leaf = leaf.as_ref().map(|c| c.as_slice()).transpose()?;
        let n = groups.len();
        for len in [
            lat.len(),
            lon.len(),
            cover.len(),
            u.len(),
            town_u.len(),
            leaf.map_or(n, <[bool]>::len),
        ] {
            check(len, n)?;
        }
        let dem = elevation.is_some();
        let (mut out, palms) = py.detach(|| {
            let mut out = Vec::with_capacity(n);
            let mut palms = Vec::new();
            for i in 0..n {
                let g = self.nz.species(
                    groups[i],
                    lat[i],
                    lon[i],
                    cover[i],
                    u[i],
                    town_u[i],
                    leaf.is_some_and(|v| v[i]),
                );
                out.push(g);
                if dem && g == self.nz.trees[3] {
                    palms.push(i)
                }
            }
            (out, palms)
        });
        if let Some(sample) = elevation.filter(|_| !palms.is_empty()) {
            let selected = |v: &[f64]| {
                palms
                    .iter()
                    .map(|&i| v[i])
                    .collect::<Vec<_>>()
                    .into_pyarray(py)
            };
            let raw = sample.call1((selected(lat), selected(lon)))?;
            if !raw.is_none() {
                let heights = raw.extract::<Input<'_, f64>>()?;
                let z = heights.as_slice()?;
                check(z.len(), palms.len())?;
                self.nz.replace_high_palms(&mut out, &palms, z);
            }
        }
        Ok(out.into_pyarray(py))
    }
}
