//! roads.level_ranges' rules after the map's tags, a layer at a time (the road-semantics port's steps 2-4,
//! .claude/work/road_semantics_rust_plan.md): a bridge range lengthened over the roads crossing under it and onto
//! the road joined at its end (_skew_decks, _bridge_reach), a tunnel's portals moved past the roads over them
//! (_tunnel_reach), the short ground gaps between decks and between a portal and a deck made deck (_deck_gaps,
//! _portal_decks), the lidar's elevated stretches (_lidar_gaps), the grade separations' ranges merged into the map's
//! (_level_ranges) and the ground pieces at a deck's end the lidar is read along (lidar_gap_candidates). As ~100k small
//! Python calls a dense cell (dict lookups, small numpy arrays) they were ~30 % of a cold Baltimore road tile's
//! planning (py-spy, 2026-11-10); here a cell's are 3.5-5x quicker. The Python's numbers bit for bit: numpy's pairwise
//! sums and interp, libm's hypot / cos, Python's min / max (the first of equals); checked against it on 225k road
//! features of 198 cells in 20 places and 2k synthetic ones (the commit's message).
//!
//! Kinds: 1 bridge, 2 tunnel (so ranges sort as Python's ("bridge" < "tunnel") tuples), 3 ground (level_extras' input).
//!
//! The rules themselves are in core.rs and meet.rs, without PyO3 or NumPy; here is what Python calls.
pub mod core;
pub mod meet;

use numpy::{IntoPyArray, PyArray1, PyArray2, PyReadonlyArray1, PyReadonlyArray2};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::levels::{level_rule, ranges};
pub(crate) use self::core::ground_pieces;
use self::core::{Geo, Level, Prm, Widths, P};
use self::ranges::R;

/// Ranges per feature from (off (n + 1,), rng (m, 2), kind (m,)).
fn ranges_of(off: &PyReadonlyArray1<i64>, rng: &PyReadonlyArray2<f64>, kind: &PyReadonlyArray1<i8>) -> Vec<Vec<R>> {
    let (off, rng, kind) = (off.as_array(), rng.as_array(), kind.as_array());
    (0..off.len().saturating_sub(1)).map(|i| {
        (off[i] as usize..off[i + 1] as usize).map(|r| (rng[[r, 0]], rng[[r, 1]], kind[r])).collect()
    }).collect()
}

type Out<'py> = (Bound<'py, PyArray1<i64>>, Bound<'py, PyArray2<f64>>, Bound<'py, PyArray1<i8>>);

fn ranges_out<'py>(py: Python<'py>, got: &[Vec<R>]) -> Out<'py> {
    let mut off = vec![0i64; got.len() + 1];
    let (mut flat, mut kinds) = (Vec::new(), Vec::new());
    for (i, g) in got.iter().enumerate() {
        for &(a, b, k) in g {
            flat.push(a);
            flat.push(b);
            kinds.push(k);
        }
        off[i + 1] = kinds.len() as i64;
    }
    let m = kinds.len();
    (off.into_pyarray(py), numpy::ndarray::Array2::from_shape_vec((m, 2), flat).expect("ranges").into_pyarray(py),
     kinds.into_pyarray(py))
}

/// lonlat (k, 2) and its offsets (mapgeom.Features).
fn geo_of(lonlat: &PyReadonlyArray2<f64>, co: &PyReadonlyArray1<i64>, ro: &PyReadonlyArray1<i64>,
       po: &PyReadonlyArray1<i64>) -> PyResult<Geo> {
    let ll = lonlat.as_array();
    if ll.ncols() != 2 && ll.nrows() > 0 {
        return Err(PyValueError::new_err("level rules: lonlat (k, 2)"));
    }
    let us = |a: &PyReadonlyArray1<i64>| a.as_array().iter().map(|&v| v.max(0) as usize).collect::<Vec<_>>();
    Ok(Geo { ll: (0..ll.nrows()).map(|k| [ll[[k, 0]], ll[[k, 1]]]).collect(), co: us(co), ro: us(ro), po: us(po) })
}

/// roads._portals_elsewhere: a road's ranges after the tunnel rule in its own cell (got; base: as they were before it)
/// with the portals that lie in another cell where the rule put them there (theirs, theirs_base: that cell's copy's, as
/// fractions of this one's length; within: per theirs_base range, do its two ends lie in that cell). A cell's rule knows
/// the roads and tracks over a portal only where they are in the cell: I-895's, at home 3 km from the Harbor Tunnel's north
/// mouths, did not see Keith Avenue there. tol: two ends this near (a fraction) are one. A portal either cell carries
/// out goes with the one that carries it further; one that lies in the other cell is moved into the tunnel as there.
/// Kinds as LevelLayer.rules. Pure. (core::tunnel_ends_elsewhere)
#[pyfunction]
pub fn tunnel_ends_elsewhere(base: Vec<R>, got: Vec<R>, theirs_base: Vec<R>, theirs: Vec<R>, within: Vec<(bool, bool)>,
                             tol: f64) -> PyResult<Vec<R>> {
    self::core::tunnel_ends_elsewhere(base, got, theirs_base, theirs, within, tol).map_err(PyValueError::new_err)
}

/// A road layer as roads.level_ranges' rules read it, made once per layer (kept on feats: its geometry, every feature's
/// raw_level_ranges, their boxes, first rings' ends and bridge ends, _near_bridge_ends and the bridges' reach as they
/// are worked out), so that one feature's rules cost that feature's work (a layer's arrays for each were seconds a
/// dense cell when asked feature by feature).
#[pyclass(module = "earthfast", frozen)]
pub struct LevelLayer(Level);

#[pymethods]
impl LevelLayer {
    /// lonlat (k, 2) and its offsets (mapgeom.Features); raw_off (n + 1,) / raw_rng (m, 2) / raw_kind (m,): every
    /// feature's raw_level_ranges.
    #[new]
    #[allow(clippy::too_many_arguments)]
    fn new(py: Python<'_>, lonlat: PyReadonlyArray2<'_, f64>, coord_off: PyReadonlyArray1<'_, i64>,
           ring_off: PyReadonlyArray1<'_, i64>, part_off: PyReadonlyArray1<'_, i64>, raw_off: PyReadonlyArray1<'_, i64>,
           raw_rng: PyReadonlyArray2<'_, f64>, raw_kind: PyReadonlyArray1<'_, i8>) -> PyResult<LevelLayer> {
        let geo = geo_of(&lonlat, &coord_off, &ring_off, &part_off)?;
        let raw = ranges_of(&raw_off, &raw_rng, &raw_kind);
        if raw.len() != geo.n() {
            return Err(PyValueError::new_err("LevelLayer: a raw range list per feature"));
        }
        Ok(py.detach(|| LevelLayer(Level::new(geo, raw))))
    }

    /// roads._near_bridge_ends: (n,) per feature, or None (no pre-check: ends past 89 deg).
    fn near<'py>(&self, py: Python<'py>) -> Option<Bound<'py, PyArray1<bool>>> {
        self.0.near.as_ref().map(|v| v.clone().into_pyarray(py))
    }

    /// Features tgt's level ranges after the steps (bits: 1 _skew_decks, 2 _lidar_gaps, 4 _deck_gaps, 8 _portal_decks
    /// alone, in that order) from their ranges tin (tin_off (t + 1,), tin_rng, tin_kind). spec / spec_w: road_specs (1
    /// and its width where a feature has one); sk / sw: _structure_width (0 not made, 1 None, 2 sw); lid_off (t + 1,,
    /// or empty: none) / lid_pts (k, 4): each target's lidar stretches (lon, lat from, lon, lat to); prm: the rules'
    /// constants (roads._level_prm; with the four of Prm.ramps, spec holds each road's class, from 1 on). Returns (off (t + 1,), ranges (m, 2), kinds (m,)).
    #[allow(clippy::too_many_arguments)]
    fn rules<'py>(&self, py: Python<'py>, spec: PyReadonlyArray1<'py, u8>, spec_w: PyReadonlyArray1<'py, f64>,
                  sk: PyReadonlyArray1<'py, u8>, sw: PyReadonlyArray1<'py, f64>, tgt: PyReadonlyArray1<'py, i64>,
                  tin_off: PyReadonlyArray1<'py, i64>, tin_rng: PyReadonlyArray2<'py, f64>,
                  tin_kind: PyReadonlyArray1<'py, i8>, lid_off: PyReadonlyArray1<'py, i64>,
                  lid_pts: PyReadonlyArray2<'py, f64>, steps: i64, prm: PyReadonlyArray1<'py, f64>)
                  -> PyResult<Out<'py>> {
        let n = self.0.geo.n();
        let tin = ranges_of(&tin_off, &tin_rng, &tin_kind);
        let spec: Vec<u8> = spec.as_array().to_vec();
        let spec_w: Vec<f64> = spec_w.as_array().to_vec();
        let sk: Vec<u8> = sk.as_array().to_vec();
        let sw: Vec<f64> = sw.as_array().to_vec();
        let tgt: Vec<usize> = tgt.as_array().iter().map(|&v| v.max(0) as usize).collect();
        let (lo, lp) = (lid_off.as_array(), lid_pts.as_array());
        let prm: Vec<f64> = prm.as_array().to_vec();
        let prm = Prm::new(&prm).map_err(PyValueError::new_err)?;
        if spec.len() != n || spec_w.len() != n || sk.len() != n || sw.len() != n || tin.len() != tgt.len()
            || tgt.iter().any(|&i| i >= n) || (!lo.is_empty() && lo.len() != tgt.len() + 1) {
            return Err(PyValueError::new_err("LevelLayer.rules: array sizes differ"));
        }
        let lid: Vec<Vec<[P; 2]>> = if lo.is_empty() { Vec::new() } else {
            (0..tgt.len()).map(|t| (lo[t] as usize..lo[t + 1] as usize)
                .map(|k| [[lp[[k, 0]], lp[[k, 1]]], [lp[[k, 2]], lp[[k, 3]]]]).collect()).collect()
        };
        let road = Widths { spec: &spec, spec_w: &spec_w, sk: &sk, sw: &sw };
        let got = py.detach(|| self.0.rules(&road, &tgt, tin, &lid, steps, &prm)).map_err(PyValueError::new_err)?;
        Ok(ranges_out(py, &got))
    }

    /// roads.lidar_gap_candidates' lines: the drawn roads' ground pieces (rule ranges rule_*, have_rule: the features
    /// rule_level_ranges_near holds) with an end within prm[1] m of a bridge piece's end (any road's: its rule ranges'
    /// bridge pieces split at the level rule's local levels, lv_*: feature, start, end, Python's str of the value),
    /// from that end outward, prm[2] m at most; sk / sw: _structure_width as rules takes it; prm[0]: MIN_PART. Returns
    /// (feature (c,), line offsets (c + 1,), lines (k, 2) lon / lat, half widths (c,)).
    #[allow(clippy::too_many_arguments, clippy::type_complexity)]
    fn lidar_lines<'py>(&self, py: Python<'py>, rule_off: PyReadonlyArray1<'py, i64>,
                        rule_rng: PyReadonlyArray2<'py, f64>, rule_kind: PyReadonlyArray1<'py, i8>,
                        have_rule: PyReadonlyArray1<'py, u8>, sk: PyReadonlyArray1<'py, u8>,
                        sw: PyReadonlyArray1<'py, f64>, lv_feat: PyReadonlyArray1<'py, i64>,
                        lv_start: PyReadonlyArray1<'py, f64>, lv_end: PyReadonlyArray1<'py, f64>,
                        lv_values: Vec<String>, prm: PyReadonlyArray1<'py, f64>)
                        -> PyResult<(Bound<'py, PyArray1<i64>>, Bound<'py, PyArray1<i64>>, Bound<'py, PyArray2<f64>>,
                                     Bound<'py, PyArray1<f64>>)> {
        let n = self.0.geo.n();
        let rule = ranges_of(&rule_off, &rule_rng, &rule_kind);
        let have: Vec<u8> = have_rule.as_array().to_vec();
        let (sk, sw): (Vec<u8>, Vec<f64>) = (sk.as_array().to_vec(), sw.as_array().to_vec());
        let prm: Vec<f64> = prm.as_array().to_vec();
        let (lf, ls, le) = (lv_feat.as_array(), lv_start.as_array(), lv_end.as_array());
        if rule.len() != n || have.len() != n || sk.len() != n || sw.len() != n || prm.len() < 3
            || lf.len() != ls.len() || lf.len() != le.len() || lf.len() != lv_values.len() {
            return Err(PyValueError::new_err("LevelLayer.lidar_lines: array sizes differ"));
        }
        // each feature's level rule rows, in the table's order (mapgeom.RuleTable.rows)
        let mut lv: Vec<Vec<(f64, f64, f64)>> = vec![Vec::new(); n];
        for j in 0..lf.len() {
            let f = lf[j];
            if f >= 0 && (f as usize) < n {
                if let Some(r) = level_rule(ls[j], le[j], &lv_values[j]) {
                    lv[f as usize].push(r);
                }
            }
        }
        let prm = [prm[0], prm[1], prm[2]];
        let got = py.detach(|| self.0.lidar_lines(&rule, &have, &sk, &sw, &lv, prm)).map_err(PyValueError::new_err)?;
        let mut off = vec![0i64; got.len() + 1];
        let (mut feat, mut pts, mut half) = (Vec::with_capacity(got.len()), Vec::new(), Vec::with_capacity(got.len()));
        for (c, (i, line, h)) in got.iter().enumerate() {
            feat.push(*i as i64);
            half.push(*h);
            for p in line {
                pts.push(p[0]);
                pts.push(p[1]);
            }
            off[c + 1] = (pts.len() / 2) as i64;
        }
        let k = pts.len() / 2;
        Ok((feat.into_pyarray(py), off.into_pyarray(py),
            numpy::ndarray::Array2::from_shape_vec((k, 2), pts).expect("lines").into_pyarray(py),
            half.into_pyarray(py)))
    }
}

/// roads._level_ranges' merge for rows of features: the map's ranges (tags: tag_level_ranges) with the grade
/// separations' (extra: 1 bridge, 3 ground: an underpass, its tunnel made ground; others left out) where no range of
/// the map's is. Returns (off, ranges, kinds) per row.
#[pyfunction]
pub fn level_extras<'py>(py: Python<'py>, tag_off: PyReadonlyArray1<'py, i64>, tag_rng: PyReadonlyArray2<'py, f64>,
                         tag_kind: PyReadonlyArray1<'py, i8>, ex_off: PyReadonlyArray1<'py, i64>,
                         ex_rng: PyReadonlyArray2<'py, f64>, ex_kind: PyReadonlyArray1<'py, i8>) -> PyResult<Out<'py>> {
    let tags = ranges_of(&tag_off, &tag_rng, &tag_kind);
    let extra = ranges_of(&ex_off, &ex_rng, &ex_kind);
    if tags.len() != extra.len() {
        return Err(PyValueError::new_err("level_extras: rows differ"));
    }
    let got: Vec<Vec<R>> = tags.into_iter().zip(&extra).map(|(tags, extra)| self::core::with_extras(tags, extra)).collect();
    Ok(ranges_out(py, &got))
}
