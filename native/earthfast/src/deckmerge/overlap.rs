//! One solver for a chain of decks. Keep Python's graph callback and level comparisons at the boundary.
//! The rounds run on one compact topology, without returning any intermediate vectors through NumPy.
mod core;
use self::core::{envelope, smooth, Part};
use super::{pulls, Blocks};
use crate::dm::Dm;
use numpy::{
    ndarray::{ArrayView1, ArrayView2},
    PyArray1, PyArray2, PyReadonlyArray1, PyReadonlyArray2, PyUntypedArrayMethods,
};
use pyo3::{
    basic::CompareOp,
    exceptions::{PyIndexError, PyOverflowError, PyValueError},
    prelude::*,
    types::PyDict,
};

#[pyfunction]
fn deck_ground_envelope<'py>(
    py: Python<'py>,
    s: PyReadonlyArray1<'py, f64>,
    g: PyReadonlyArray1<'py, f64>,
    grade: f64,
    curve: f64,
) -> PyResult<Bound<'py, PyArray1<f64>>> {
    let (s, g) = (s.as_slice()?, g.as_slice()?);
    // The old reduction read at most 512 source rows per block. It broadcast
    // a single height over the block and ignored surplus rows after a full block.
    let mut heights = Vec::new();
    let g = if g.len() != s.len() {
        for start in (0..s.len()).step_by(512) {
            let n = (s.len() - start).min(512);
            let m = g.len().saturating_sub(start).min(512);
            if m == 1 {
                heights.resize(start + n, g[start]);
            } else if m == n {
                heights.extend_from_slice(&g[start..start + n]);
            } else if n == 1 {
                let h = g
                    .get(start..start + m)
                    .unwrap_or(&[])
                    .iter()
                    .copied()
                    .reduce(|a, b| if a.is_nan() || a > b { a } else { b })
                    .ok_or_else(|| {
                        PyValueError::new_err("zero-size array to reduction operation maximum which has no identity")
                    })?;
                heights.push(h);
            } else {
                let len = s.len();
                return Err(PyValueError::new_err(format!(
                    "operands could not be broadcast together with shapes ({m},1) ({n},{len}) "
                )));
            }
        }
        &heights
    } else {
        g
    };
    let out = py.detach(|| envelope(s, g, grade, curve));
    Ok(PyArray1::from_slice(py, &out))
}

#[pyfunction]
fn deck_smooth<'py>(
    py: Python<'py>,
    z: PyReadonlyArray1<'py, f64>,
    step: f64,
    sigma: f64,
    radius: f64,
) -> PyResult<Bound<'py, PyArray1<f64>>> {
    let z = z.as_slice()?;
    let out = py.detach(|| smooth(z, step, sigma, radius as usize));
    Ok(PyArray1::from_slice(py, &out))
}

type Edge<'py> = (usize, usize, PyReadonlyArray1<'py, f64>);
type Config = (f64, f64, f64, f64);

struct Chain {
    parts: Vec<Part>,
    xy: Vec<f64>,
    off: Vec<i64>,
    pairs: Vec<i64>,
    dual: Vec<u8>,
    ends: Vec<bool>,
}

fn vector<'py>(obj: &Bound<'py, PyAny>) -> PyResult<Vec<f64>> {
    if let Ok(v) = obj.extract::<PyReadonlyArray1<f64>>() {
        if let Ok(s) = v.as_slice() {
            return Ok(s.to_vec());
        }
    }
    let a = obj
        .py()
        .import("numpy")?
        .call_method1("require", (obj, "float64", "CA"))?;
    Ok(a.extract::<PyReadonlyArray1<f64>>()?.as_slice()?.to_vec())
}

impl Chain {
    fn read(lines: Vec<Bound<'_, PyAny>>, edges: Vec<Edge<'_>>, deg: Vec<i64>) -> PyResult<Self> {
        let mut parts = Vec::with_capacity(lines.len());
        let mut off = vec![0i64];
        let mut xy = Vec::new();
        if edges.len() != lines.len() {
            return Err(PyValueError::new_err("expected one edge per line"));
        }
        for (line, (a, b, arc)) in lines.into_iter().zip(edges) {
            let s = arc.as_slice()?.to_vec();
            let n = s.len();
            if a >= deg.len() || b >= deg.len() || n == 0 {
                return Err(PyValueError::new_err("invalid deck edge"));
            }
            let f32_line = line.cast::<PyArray2<f32>>().is_ok();
            let points = match line.extract::<PyReadonlyArray2<f64>>() {
                Ok(v) if v.is_aligned() => v,
                _ => line
                    .py()
                    .import("numpy")?
                    .call_method1("require", (&line, "float64", "CA"))?
                    .extract()?,
            };
            if !points.is_aligned() || points.shape()[0] != n || points.shape()[1] < 2 {
                return Err(PyValueError::new_err("invalid deck coordinates"));
            }
            let (mut lo, mut hi) = ([f64::INFINITY; 2], [f64::NEG_INFINITY; 2]);
            let v = points.as_array();
            for row in v.rows() {
                for k in 0..2 {
                    let x = row[k];
                    xy.push(x);
                    if x < lo[k] || x.is_nan() {
                        lo[k] = x;
                    }
                    if x > hi[k] || x.is_nan() {
                        hi[k] = x;
                    }
                }
            }
            // _chain_graph already computed the exact f64 arc. For f32 lines the old
            // smoothing step used diff, hypot and cumulative sum each rounded to f32.
            let count = n.saturating_sub(1).max(1);
            let step = if f32_line {
                let mut arc = 0f32;
                for i in 1..n {
                    let dx = (v[[i, 0]] - v[[i - 1, 0]]) as f32;
                    let dy = (v[[i, 1]] - v[[i - 1, 1]]) as f32;
                    arc += (dx as f64).dhypot(dy as f64) as f32;
                }
                (arc / count as f32) as f64
            } else {
                s[n - 1] / count as f64
            };
            parts.push(Part {
                a,
                b,
                s,
                step,
                f32_line,
                lo,
                hi,
            });
            off.push((xy.len() / 2) as i64);
        }
        Ok(Self {
            parts,
            off,
            xy,
            pairs: vec![],
            dual: vec![],
            ends: deg.into_iter().map(|d| d == 1).collect(),
        })
    }

    fn related(&mut self, levels: &Bound<'_, PyAny>) -> PyResult<()> {
        let n = self.parts.len();
        let lv = if levels.is_none() || n == 0 {
            None
        } else {
            let v = levels.try_iter()?.take(n).collect::<PyResult<Vec<_>>>()?;
            if v.len() != n && v.len() != 1 {
                return Err(PyValueError::new_err(format!(
                    "could not broadcast input array from shape ({},) into shape ({n},)",
                    v.len()
                )));
            }
            Some(v)
        };
        for (i, a) in self.parts.iter().enumerate() {
            for (j, b) in self.parts.iter().enumerate() {
                if i == j || !a.nearby(b) {
                    continue;
                }
                if !a.shares_end(b) {
                    let Some(v) = &lv else { continue };
                    if v[j % v.len()]
                        .rich_compare(&v[i % v.len()], CompareOp::Ne)?
                        .is_truthy()?
                    {
                        continue;
                    }
                }
                self.pairs.extend([i as i64, j as i64]);
            }
        }
        Ok(())
    }

    fn solve(
        &self,
        base: &[f64],
        widths: &[f64],
        rounds: usize,
        reach: &[f64],
        config: Config,
    ) -> Result<Vec<Vec<f64>>, String> {
        let (touch, dual_m, grade, sigma) = config;
        let xy = ArrayView2::from_shape((self.xy.len() / 2, 2), &self.xy).expect("xy pairs");
        let off = ArrayView1::from(&self.off);
        let pairs = ArrayView2::from_shape((self.dual.len(), 2), &self.pairs).expect("part pairs");
        let blocks = Blocks::of(&xy, &off);
        let span = |i: usize| self.off[i] as usize..self.off[i + 1] as usize;
        let caps: Vec<_> = self
            .parts
            .iter()
            .enumerate()
            .map(|(i, p)| p.caps(&base[span(i)], &self.ends, grade))
            .collect();
        let mut z = base.to_vec();
        for _ in 0..rounds {
            let (acc, cnt, up) = pulls(
                &blocks,
                xy,
                off,
                ArrayView1::from(&z),
                off,
                ArrayView1::from(widths),
                pairs,
                ArrayView1::from(&self.dual),
                touch,
                dual_m,
            )?;
            for (i, p) in self.parts.iter().enumerate() {
                p.update(
                    &mut z[span(i)],
                    &acc[span(i)],
                    &cnt[span(i)],
                    &up[span(i)],
                    &reach[span(i)],
                    &self.ends,
                    grade,
                    &caps[i],
                );
            }
        }
        let mut out = Vec::with_capacity(self.parts.len());
        for (i, p) in self.parts.iter().enumerate() {
            let mut sm = if p.s.len() > 3 {
                // A float32 step also rounds the division before ceil, which can
                // change the smoothing radius by one sample at an exact boundary.
                let radius = if p.f32_line {
                    ((3. * sigma) as f32 / p.step as f32).ceil() as f64
                } else {
                    (3. * sigma / p.step).ceil()
                };
                if radius.is_infinite() {
                    return Err("cannot convert float infinity to integer".into());
                }
                if radius.is_nan() {
                    return Err("cannot convert float NaN to integer".into());
                }
                smooth(&z[span(i)], p.step, sigma, radius as usize)
            } else {
                z[span(i)].to_vec()
            };
            core::floor(&mut sm, &base[span(i)]);
            out.push(sm);
        }
        Ok(out)
    }
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn deck_overlaps<'py>(
    py: Python<'py>,
    lines: Vec<Bound<'py, PyAny>>,
    zs: &Bound<'py, PyAny>,
    widths: &Bound<'py, PyAny>,
    levels: &Bound<'py, PyAny>,
    rounds: i64,
    edges: Vec<Edge<'py>>,
    deg: PyReadonlyArray1<'py, i64>,
    adj: &Bound<'py, PyAny>,
    distances: &Bound<'py, PyAny>,
    config: Config,
) -> PyResult<Bound<'py, PyAny>> {
    let mut chain = Chain::read(lines, edges, deg.as_slice()?.to_vec())?;
    chain.related(levels)?;
    if chain.pairs.is_empty() {
        return Ok(zs.clone());
    }
    let mut base = Vec::with_capacity(chain.xy.len() / 2);
    for (i, p) in chain.parts.iter().enumerate() {
        let z = vector(&zs.get_item(i)?)?;
        if z.is_empty() {
            return Err(PyIndexError::new_err("index 0 is out of bounds for axis 0 with size 0"));
        }
        if z.len() != p.s.len() {
            return Err(PyValueError::new_err("operands could not be broadcast together"));
        }
        base.extend(z);
    }
    let mut reach = vec![f64::INFINITY; base.len()];
    for (i, p) in chain.parts.iter().enumerate() {
        for (node, at) in [(p.a, chain.off[i] as usize), (p.b, chain.off[i + 1] as usize - 1)] {
            let zend = base[at];
            if !chain.ends[node] || !zend.is_finite() {
                continue;
            }
            let seeds = PyDict::new(py);
            seeds.set_item(node, 0.)?;
            let d = vector(&distances.call1((adj, seeds))?)?;
            if d.len() != chain.ends.len() {
                return Err(PyValueError::new_err("invalid deck distances"));
            }
            for (k, q) in chain.parts.iter().enumerate() {
                q.bound(
                    &mut reach[chain.off[k] as usize..chain.off[k + 1] as usize],
                    &d,
                    zend,
                    config.2,
                );
            }
        }
    }
    core::floor(&mut reach, &base);
    for ij in chain.pairs.chunks_exact(2) {
        let dual = !levels.is_none()
            && levels
                .get_item(ij[0])?
                .rich_compare(levels.get_item(ij[1])?, CompareOp::Eq)?
                .is_truthy()?;
        chain.dual.push(u8::from(dual));
    }
    let widths = vector(widths)?;
    if widths.len() < chain.parts.len() {
        return Err(PyValueError::new_err("expected one width per line"));
    }
    let out = py
        .detach(|| chain.solve(&base, &widths, rounds.max(0) as usize, &reach, config))
        .map_err(|e| {
            if e == "cannot convert float infinity to integer" {
                PyOverflowError::new_err(e)
            } else {
                PyValueError::new_err(e)
            }
        })?;
    Ok(pyo3::types::PyList::new(py, out.iter().map(|v| PyArray1::from_slice(py, v)))?.into_any())
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("DECK_OVERLAP_ABI", 1)?;
    m.add_function(wrap_pyfunction!(deck_ground_envelope, m)?)?;
    m.add_function(wrap_pyfunction!(deck_smooth, m)?)?;
    m.add_function(wrap_pyfunction!(deck_overlaps, m)?)?;
    Ok(())
}
