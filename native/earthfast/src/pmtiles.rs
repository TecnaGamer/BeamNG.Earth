//! Transitional NumPy adapter for development callers. The native host
//! imports the same archive and layer implementation directly.
#[path = "pmtiles/native.rs"]
mod native;
pub use archive::{gunzip, parse_dir, ranges, tile_id, Entry};
// Used by the sibling archive and elevation adapters when enabled.
#[allow(unused_imports)]
pub use archive::find;
use native::{archive, Request, Session, Spec};
use numpy::ndarray::Array2;
use numpy::{IntoPyArray, PyArray1};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};

#[pyfunction]
pub fn pmt_tile_id(z: u8, x: u64, y: u64) -> u64 {
    tile_id(z, x, y)
}

#[pyfunction]
pub fn pmt_header<'py>(py: Python<'py>, data: &[u8]) -> PyResult<Bound<'py, PyDict>> {
    let header = archive::Header::parse(data).map_err(PyValueError::new_err)?;
    let d = PyDict::new(py);
    for (name, value) in header.fields() {
        d.set_item(name, value)?;
    }
    Ok(d)
}

#[pyfunction]
pub fn pmt_find(py: Python<'_>, dir: &[u8], t: u64) -> PyResult<Option<(u64, u64, bool)>> {
    py.detach(|| archive::lookup(dir, t))
        .map(|e| e.map(Entry::location))
        .map_err(PyValueError::new_err)
}

#[pyfunction]
pub fn pmt_find_many(
    py: Python<'_>,
    dir: &[u8],
    ids: Vec<u64>,
) -> PyResult<Vec<Option<(u64, u64, bool)>>> {
    py.detach(|| archive::lookup_many(dir, &ids))
        .map(|v| v.into_iter().map(|e| e.map(Entry::location)).collect())
        .map_err(PyValueError::new_err)
}

#[pyfunction]
pub fn pmt_ranges(
    offsets: Vec<u64>,
    lengths: Vec<u64>,
    gap: u64,
    max_len: u64,
) -> Vec<(u64, u64, Vec<usize>)> {
    ranges(&offsets, &lengths, gap, max_len)
}
#[cfg(test)]
mod range_tests {
    use super::*;

    #[test]
    fn adjacent_tiles_merge_within_the_cap() {
        // three adjacent tiles, one far away, one sharing the first's bytes (a deduplicated entry)
        let off = [100u64, 150, 175, 10_000, 100];
        let len = [50u64, 25, 25, 10, 50];
        let r = ranges(&off, &len, 0, 1 << 20);
        assert_eq!(
            r,
            vec![(100, 200, vec![0, 4, 1, 2]), (10_000, 10_010, vec![3])]
        );
        let capped = ranges(&off, &len, 0, 80);
        assert_eq!(capped[0], (100, 175, vec![0, 4, 1]));
        assert_eq!(capped[1], (175, 200, vec![2]));
        assert_eq!(
            ranges(&[0, 70], &[50, 10], 20, 1 << 20),
            vec![(0, 80, vec![0, 1])]
        );
    }

    #[test]
    fn find_many_answers_tiles_runs_and_leaves() {
        // a directory: tile 5 (run 1), tiles 7..9 (run 3), a leaf pointer at 20 (run 0)
        let mut b = Vec::new();
        let push = |b: &mut Vec<u8>, mut v: u64| loop {
            let c = (v & 0x7f) as u8;
            v >>= 7;
            if v == 0 {
                b.push(c);
                break;
            }
            b.push(c | 0x80);
        };
        push(&mut b, 3);
        for d in [5u64, 2, 13] {
            push(&mut b, d);
        }
        for r in [1u64, 3, 0] {
            push(&mut b, r);
        }
        for l in [10u64, 20, 99] {
            push(&mut b, l);
        }
        for o in [1u64, 0, 1] {
            push(&mut b, o);
        }
        let e = parse_dir(&b).unwrap();
        let q: Vec<Option<(u64, u64, bool)>> = [5u64, 6, 8, 10, 25, 4]
            .iter()
            .map(|&t| find(&e, t).map(|x| (x.offset, x.length, x.run == 0)))
            .collect();
        assert_eq!(
            q,
            vec![
                Some((0, 10, false)),
                None,
                Some((10, 20, false)),
                None,
                Some((0, 99, true)),
                None
            ]
        );
    }
}

/// A cell's layer from its PMTiles tiles (see the module docstring). tiles: [(z, x, y, tile bytes)] (absent tiles:
/// empty bytes); cell: the map cell (z, x, y); tz: the tiles' zoom; text / float / bool: the layer's columns
/// (overture.LAYERS); clip: polygons cut to the cell; road_rules: the roads layer's rule tables; src_own: the
/// feature's own source for src_* (the roads'); cap: the farthest ring of tiles (from the cell's) a feature is
/// followed into; fetch: fetch([(z, x, y)]) -> [bytes] (b"": none in the archive), called with the tiles the
/// features still need, at most max_rounds - 1 times (each tile decoded once in the call); cache_key: the archive's
/// identity (release, theme, ETag): its decompressed tiles kept per process (RAWS), none when empty. The result also
/// says which tiles were read ("tiles"), the rounds, and the features still cut at the end ("partial_ids").
#[pyfunction]
#[pyo3(signature = (layer, mvt_layer, tiles, cell, tz, text, float, boolean, clip, road_rules, src_own, cap,
                    fetch=None, max_rounds=8, cache_key=String::new()))]
#[allow(clippy::too_many_arguments)]
pub fn pmt_layer<'py>(
    py: Python<'py>,
    layer: String,
    mvt_layer: String,
    tiles: Vec<(u8, i64, i64, Bound<'py, PyBytes>)>,
    cell: (u8, i64, i64),
    tz: u8,
    text: Vec<String>,
    float: Vec<String>,
    boolean: Vec<String>,
    clip: bool,
    road_rules: bool,
    src_own: bool,
    cap: i64,
    fetch: Option<Bound<'py, PyAny>>,
    max_rounds: usize,
    cache_key: String,
) -> PyResult<Bound<'py, PyDict>> {
    let request = Request {
        spec: Spec {
            layer,
            text,
            float,
            boolean,
            clip,
            road_rules,
            src_own,
        },
        mvt_layer,
        cell,
        tz,
        cap,
        max_rounds,
        cache_key,
    };
    let mut session = Session::default();
    let mut next = tiles
        .into_iter()
        .map(|(z, x, y, b)| (z, x, y, b.as_bytes().to_vec()))
        .collect();
    let out = if let Some(f) = fetch {
        loop {
            let out = py
                .detach(|| request.advance(&mut session, next, true))
                .map_err(PyValueError::new_err)?;
            if !request.more(&out) {
                break out;
            };
            let got = f.call1((PyList::new(py, out.need.iter().copied())?,))?;
            let bodies = got
                .extract::<Vec<Bound<'py, PyBytes>>>()?
                .iter()
                .map(|b| b.as_bytes().to_vec())
                .collect();
            next = out.follow(bodies).map_err(PyValueError::new_err)?;
        }
    } else {
        py.detach(|| request.decode(next, None))
            .map_err(PyValueError::new_err)?
    };
    let d = PyDict::new(py);
    d.set_item("need", out.need)?;
    d.set_item("partial", out.partial)?;
    d.set_item("partial_ids", out.partial_ids)?;
    d.set_item("rounds", out.rounds)?;
    d.set_item("tiles", out.tiles)?;
    let c = out.columns;
    let lonlat = Array2::from_shape_vec((c.lonlat.len(), 2), c.lonlat.into_flattened())
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    d.set_item("ids", c.ids)?;
    d.set_item("kind", c.kind.into_pyarray(py))?;
    d.set_item("part_off", c.part_off.into_pyarray(py))?;
    d.set_item("ring_off", c.ring_off.into_pyarray(py))?;
    d.set_item("coord_off", c.coord_off.into_pyarray(py))?;
    d.set_item("lonlat", lonlat.into_pyarray(py))?;
    d.set_item("clipped", c.clipped.into_pyarray(py))?;
    d.set_item("cx", c.cx.into_pyarray(py))?;
    d.set_item("cy", c.cy.into_pyarray(py))?;
    let td = PyDict::new(py);
    let mut text = c.text;
    for name in &request.spec.text {
        if let Some(values) = text.remove(name) {
            td.set_item(name, values)?;
        }
    }
    d.set_item("text", td)?;
    let fd = PyDict::new(py);
    let mut float = c.float;
    for name in &request.spec.float {
        if let Some(values) = float.remove(name) {
            fd.set_item(name, values.into_pyarray(py))?;
        }
    }
    d.set_item("float", fd)?;
    let bd = PyDict::new(py);
    let mut boolean = c.boolean;
    for name in &request.spec.boolean {
        if let Some(values) = boolean.remove(name) {
            bd.set_item(name, values.into_pyarray(py))?;
        }
    }
    d.set_item("bool", bd)?;
    let rd = PyDict::new(py);
    let mut rules = c.rules;
    for name in native::RULE_NAMES {
        if let Some(r) = rules.remove(name) {
            let feat: Bound<'_, PyArray1<i32>> = r.feat.into_pyarray(py);
            if r.is_text {
                rd.set_item(
                    name,
                    (
                        feat,
                        r.text,
                        r.start.into_pyarray(py),
                        r.end.into_pyarray(py),
                    ),
                )?;
            } else {
                rd.set_item(
                    name,
                    (
                        feat,
                        r.num.into_pyarray(py),
                        r.start.into_pyarray(py),
                        r.end.into_pyarray(py),
                    ),
                )?;
            }
        }
    }
    d.set_item("rules", rd)?;
    let sl = PyList::empty(py);
    for ((ds, lic), count) in c.sources {
        sl.append((ds, lic, count))?;
    }
    d.set_item("sources", sl)?;
    Ok(d)
}
