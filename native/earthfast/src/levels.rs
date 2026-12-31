//! A road layer's off-ground ranges from its map tags, every feature at once (roads.tag_level_ranges: 0.3-0.8 s of a
//! cold Manhattan tile's cell facts as ~65k Python calls, 2026-11-02; the road-semantics port's first step,
//! .claude/work/road_semantics_rust_plan.md).
//!
//! Kinds: 1 bridge, 2 tunnel (so (start, end, kind) tuples sort as Python's ("bridge" < "tunnel")).
pub(crate) mod ranges;
pub(crate) use ranges::{level_rule, level_spans, np_pairwise, np_sum, R};

use numpy::{IntoPyArray, PyArray1, PyArray2, PyReadonlyArray1, PyReadonlyArray2};
use pyo3::prelude::*;

/// Preserve the local level along an already classified bridge. Merged Overture features can carry
/// several levels: promoting the whole feature to their maximum loses deck-over-deck ordering (#866).
#[pyfunction]
pub fn bridge_level_spans<'py>(py: Python<'py>, ranges: PyReadonlyArray2<'py, f64>,
    starts: PyReadonlyArray1<'py, f64>, ends: PyReadonlyArray1<'py, f64>, values: Vec<String>, min_part: f64)
    -> PyResult<(Bound<'py, PyArray2<f64>>, Bound<'py, PyArray1<f64>>)> {
    let ranges = ranges.as_array();
    let starts = starts.as_array();
    let ends = ends.as_array();
    if ranges.ncols() != 2 || starts.len() != ends.len() || starts.len() != values.len() {
        return Err(pyo3::exceptions::PyValueError::new_err("bridge level rule shapes differ"));
    }
    let rules: Vec<(f64, f64, f64)> = values.iter().enumerate()
        .filter_map(|(i, v)| level_rule(starts[i], ends[i], v)).collect();
    let ranges: Vec<(f64, f64)> = ranges.rows().into_iter().map(|r| (r[0], r[1])).collect();
    let result = level_spans(&ranges, &rules, min_part);
    let xy: Vec<f64> = result.iter().flat_map(|r| [r.0, r.1]).collect();
    let levels: Vec<f64> = result.iter().map(|r| r.2).collect();
    Ok((numpy::ndarray::Array2::from_shape_vec((result.len(), 2), xy).unwrap().into_pyarray(py),
        levels.into_pyarray(py)))
}

/// roads._feature_length_m of the rings ring_off[part_off[i]]..ring_off[part_off[i + 1]].
pub(crate) fn feature_length(ll: &numpy::ndarray::ArrayView2<f64>, co: &[i64], ro: &[i64], po: &[i64], i: usize) -> f64 {
    let mut total = 0.0f64;
    for p in po[i] as usize..po[i + 1] as usize {
        for r in ro[p] as usize..ro[p + 1] as usize {
            let (a, b) = (co[r] as usize, co[r + 1] as usize);
            total += ranges::ring_length(b - a, |k| [ll[[a+k, 0]], ll[[a+k, 1]]]);
        }
    }
    total
}

/// roads.tag_level_ranges for features 0..n: flag rows (feature, start, end, kind) and level rows likewise (kind 0:
/// none; the rows with end <= start or kind 0 are left out here), the source way rows (feature, start, end: one per
/// way; a feature without rows is one way, its tunnel ranges all one tunnel), the
/// layer's lonlat (k, >= 2) and offsets for the lengths. Returns (off (n + 1,), ranges (m, 2), kinds (m,)): feature
/// i's ranges are rows off[i]..off[i + 1].
#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn tag_level_ranges<'py>(py: Python<'py>, n: usize, f_feat: PyReadonlyArray1<'py, i64>,
                             f_start: PyReadonlyArray1<'py, f64>, f_end: PyReadonlyArray1<'py, f64>,
                             f_kind: PyReadonlyArray1<'py, i8>, l_feat: PyReadonlyArray1<'py, i64>,
                             l_start: PyReadonlyArray1<'py, f64>, l_end: PyReadonlyArray1<'py, f64>,
                             l_kind: PyReadonlyArray1<'py, i8>, w_feat: PyReadonlyArray1<'py, i64>,
                             w_start: PyReadonlyArray1<'py, f64>, w_end: PyReadonlyArray1<'py, f64>,
                             lonlat: PyReadonlyArray2<'py, f64>,
                             coord_off: PyReadonlyArray1<'py, i64>, ring_off: PyReadonlyArray1<'py, i64>,
                             part_off: PyReadonlyArray1<'py, i64>, passage_m: f64)
                             -> (Bound<'py, PyArray1<i64>>, Bound<'py, PyArray2<f64>>, Bound<'py, PyArray1<i8>>) {
    #[derive(Default)]
    struct Rules {
        flags: Vec<R>,
        levels: Vec<R>,
        ways: Vec<(f64, f64)>,
    }

    // Reuse the result offsets as one-based bucket IDs until publication.
    // Most features carry no off-ground tag and need no bucket at all.
    let mut off = vec![0i64; n + 1];
    let mut tagged: Vec<Rules> = Vec::new();
    for (flag, feat, st, en, kd) in [(true, &f_feat, &f_start, &f_end, &f_kind),
                                     (false, &l_feat, &l_start, &l_end, &l_kind)] {
        let (feat, st, en, kd) = (feat.as_array(), st.as_array(), en.as_array(), kd.as_array());
        for j in 0..feat.len() {
            let i = feat[j];
            if i < 0 || i as usize >= n || kd[j] == 0 || !(en[j] > st[j]) {
                continue;
            }
            let id = &mut off[i as usize + 1];
            if *id == 0 {
                tagged.push(Rules::default());
                *id = tagged.len() as i64;
            }
            let entry = &mut tagged[*id as usize - 1];
            let rows = if flag { &mut entry.flags } else { &mut entry.levels };
            rows.push((st[j], en[j], kd[j]));
        }
    }
    let (feat, st, en) = (w_feat.as_array(), w_start.as_array(), w_end.as_array());
    for j in 0..feat.len() {
        let i = feat[j];
        if i >= 0 && (i as usize) < n && en[j] > st[j] {
            let id = off[i as usize + 1];
            if id > 0 {
                tagged[id as usize - 1].ways.push((st[j], en[j]));
            }
        }
    }
    let ll = lonlat.as_array();
    let (co, ro, po) = (coord_off.as_array(), ring_off.as_array(), part_off.as_array());
    // Only a potential tower passage needs distances. Keep strided views
    // supported without copying three full arrays on the usual path.
    let mut offsets = None;
    let mut flat: Vec<f64> = Vec::new();
    let mut kinds: Vec<i8> = Vec::new();
    for (i, slot) in off[1..].iter_mut().enumerate() {
        if *slot != 0 {
            let rules = &mut tagged[*slot as usize - 1];
            let got = ranges::merge(std::mem::take(&mut rules.flags), &mut rules.levels,
                &rules.ways, || {
                    if let (Some(c), Some(r), Some(p)) = (co.as_slice(), ro.as_slice(), po.as_slice()) {
                        return feature_length(&ll, c, r, p, i);
                    }
                    let (c, r, p) = offsets.get_or_insert_with(|| (co.to_vec(), ro.to_vec(), po.to_vec()));
                    feature_length(&ll, c, r, p, i)
                }, passage_m);
            for (a, b, k) in got {
                flat.push(a);
                flat.push(b);
                kinds.push(k);
            }
        }
        *slot = kinds.len() as i64;
    }
    let m = kinds.len();
    (off.into_pyarray(py),
     numpy::ndarray::Array2::from_shape_vec((m, 2), flat).expect("ranges").into_pyarray(py),
     kinds.into_pyarray(py))
}
