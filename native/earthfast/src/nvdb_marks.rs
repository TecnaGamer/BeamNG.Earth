//! NVDB type 99. Match an entire marking role to one survey record before
//! replacing generated paint. Ambiguous and incomplete records stay fallback.
use std::collections::{HashMap, HashSet};

use numpy::{IntoPyArray, PyArray2, PyReadonlyArray1, PyReadonlyArray2};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyBytes;
use serde_json::Value;

use crate::{dm::Dm, tilecuts};

const GRID_DEG: f64 = 0.00025;
const SEARCH_LON_DEG: f64 = 0.00035;
const SEARCH_LAT_DEG: f64 = 0.00013;
const M_PER_DEG: f64 = 111_320.0;
const MATCH_M: f64 = 2.4;
const MIN_DOT: f64 = 0.94;
const AMBIGUITY_M: f64 = 0.60;
const SAMPLE_M: f64 = 3.0;
const MAX_SAMPLES: usize = 2400;

type Point = [f64; 2];
type Cell = (i32, i32);

#[derive(Clone, Copy, PartialEq, Eq)]
enum Pattern {
    Solid,
    Short,
    Warning,
    Town,
}

impl Pattern {
    fn from_code(s: u8) -> Option<Self> {
        match s {
            b'F' => Some(Self::Short),
            b'V' => Some(Self::Warning),
            b'T' => Some(Self::Town),
            b'S' => Some(Self::Solid),
            _ => None,
        }
    }

    fn lengths(self) -> (f64, f64) {
        match self {
            Self::Solid => (0.0, 0.0),
            Self::Short => (3.0, 9.0),
            Self::Warning => (9.0, 3.0),
            Self::Town => (3.0, 3.0),
        }
    }
}

#[derive(Clone, Copy)]
struct Style {
    // -1 right, 0 centre, 1 left, in the geometry's direction.
    side: i8,
    first: Pattern,
    second: Option<Pattern>,
    width: f64,
}

#[derive(Clone, Copy)]
struct Segment {
    source: usize,
    start: Point,
    vector: Point,
    x_scale: f64,
    length: f64,
    station: f64,
}

#[pyclass]
pub struct Nvdb99Index {
    styles: Vec<Style>,
    segments: Vec<Segment>,
    cells: HashMap<Cell, Vec<usize>>,
    long_segments: Vec<usize>,
}

fn page(body: &[u8]) -> PyResult<Value> {
    let doc: Value = serde_json::from_slice(body).map_err(|e| PyValueError::new_err(e.to_string()))?;
    if !doc["objekter"].is_array() {
        return Err(PyValueError::new_err("expected an NVDB objects page"));
    }
    Ok(doc)
}

#[pyfunction]
pub fn nvdb99_next(body: &Bound<'_, PyBytes>) -> PyResult<Option<String>> {
    let doc = page(body.as_bytes())?;
    // NVDB can return the previous cursor again on its terminal empty page.
    if doc["objekter"].as_array().is_some_and(Vec::is_empty) {
        return Ok(None);
    }
    let next = &doc["metadata"]["neste"];
    if next.is_null() {
        return Ok(None);
    }
    next["start"]
        .as_str()
        .filter(|value| !value.is_empty() && value.len() <= 2048)
        .map(|value| Some(value.to_owned()))
        .ok_or_else(|| PyValueError::new_err("missing or invalid NVDB pagination cursor"))
}

fn prop<'a>(obj: &'a Value, name: &str) -> &'a Value {
    obj["egenskaper"]
        .as_array()
        .into_iter()
        .flatten()
        .find(|p| {
            p["navn"]
                .as_str()
                .is_some_and(|label| label.to_lowercase() == name)
        })
        .map_or(&Value::Null, |p| &p["verdi"])
}

fn source_side(obj: &Value) -> Option<i8> {
    let mut side = None;
    let location = &obj["lokasjon"];
    for sites in [
        &location["stedfestinger"],
        &location["vegsegmenter"],
        &location["veglenkesekvenser"],
    ] {
        let entries = match sites {
            Value::Array(values) => values.as_slice(),
            Value::Object(_) => std::slice::from_ref(sites),
            _ => continue,
        };
        for entry in entries {
            let value = match entry["sideposisjon"].as_str() {
                Some("H") => -1,
                Some("M") => 0,
                Some("V") => 1,
                None | Some("") => continue,
                _ => return None,
            };
            if side.replace(value).is_some_and(|previous| previous != value) {
                return None;
            }
        }
    }
    side
}

fn centre_patterns(name: &str) -> Option<(Pattern, Option<Pattern>)> {
    if let Some((_, code)) = name.rsplit_once('(') {
        if let Some((number, suffix)) = code.strip_suffix(')')?.split_once(['-', '–']) {
            let suffix = suffix.as_bytes();
            let first = Pattern::from_code(*suffix.first()?)?;
            if matches!(number, "1000" | "1002" | "1004") && suffix.len() == 1 {
                return Some((first, None));
            }
            if matches!(number, "1006.1" | "1006.2" | "1006.3" | "1006.4" | "1006.5")
                && suffix.len() == 2
            {
                return Some((first, Some(Pattern::from_code(suffix[1])?)));
            }
        }
    }
    let name = name.to_lowercase();
    let style = match name.as_str() {
        "sperrelinje" => (Pattern::Solid, None),
        "varsellinje" => (Pattern::Warning, None),
        "kjørefeltlinje" => (Pattern::Short, None),
        "tettstedlinje" => (Pattern::Town, None),
        "dobbel sperrelinje" => (Pattern::Solid, Some(Pattern::Solid)),
        "dobbel varsellinje" => (Pattern::Warning, Some(Pattern::Warning)),
        _ => return None,
    };
    Some(style)
}

fn classify(obj: &Value) -> Option<Style> {
    let side = source_side(obj)?;
    let name = prop(obj, "type").as_str()?.trim();
    let colour = prop(obj, "farge").as_str()?.trim().to_lowercase();
    let (first, second) = if side == 0 && colour == "gul" {
        centre_patterns(name)?
    } else if side != 0 && colour == "hvit" {
        let n = name.to_lowercase();
        if n.starts_with("kantlinje, stiplet") {
            (Pattern::Town, None)
        } else if n.starts_with("kantlinje, heltrukket") {
            (Pattern::Solid, None)
        } else {
            return None;
        }
    } else {
        return None;
    };
    let given_width = prop(obj, "bredde, enkeltlinje");
    let width = given_width
        .as_f64()
        .or_else(|| given_width.as_str()?.parse().ok())
        .filter(|w| w.is_finite())
        .unwrap_or(0.10)
        .clamp(0.08, 0.30);
    Some(Style { side, first, second, width })
}

fn norway_xy(lon: f64, lat: f64) -> bool {
    (3.9..=32.5).contains(&lon) && (57.5..=72.0).contains(&lat)
}

fn parse_coordinate(raw: &str) -> Option<Point> {
    let mut fields = raw.split_ascii_whitespace();
    let a = fields.next()?.parse::<f64>().ok()?;
    let b = fields.next()?.parse::<f64>().ok()?;
    if norway_xy(b, a) {
        Some([b, a])
    } else if norway_xy(a, b) {
        Some([a, b])
    } else {
        None
    }
}

fn parse_wkt(wkt: &str) -> Option<Vec<Vec<Point>>> {
    let (prefix, body) = wkt.trim().split_once('(')?;
    let body = body.strip_suffix(')')?;
    let kind = prefix.split_ascii_whitespace().next()?;
    let mut lines = Vec::new();
    if kind.eq_ignore_ascii_case("LINESTRING") {
        lines.push(body.split(',').map(parse_coordinate).collect::<Option<Vec<_>>>()?);
    } else if kind.eq_ignore_ascii_case("MULTILINESTRING") {
        for part in body.split(')') {
            let part = part.trim().trim_start_matches(',').trim();
            if part.is_empty() {
                continue;
            }
            lines.push(
                part.strip_prefix('(')?
                    .split(',')
                    .map(parse_coordinate)
                    .collect::<Option<Vec<_>>>()?,
            );
        }
    } else {
        return None;
    }
    Some(lines)
}

fn cell(lon: f64, lat: f64) -> Cell {
    ((lon / GRID_DEG).floor() as i32, (lat / GRID_DEG).floor() as i32)
}

fn metres(a: Point, b: Point, x_scale: f64) -> Point {
    [(b[0] - a[0]) * x_scale, (b[1] - a[1]) * M_PER_DEG]
}

fn norm(v: Point) -> f64 {
    v[0].dhypot(v[1])
}

fn dot(a: Point, b: Point) -> f64 {
    a[0] * b[0] + a[1] * b[1]
}

impl Nvdb99Index {
    fn add_line(&mut self, style: Style, line: &[Point]) {
        let source = self.styles.len();
        self.styles.push(style);
        let mut station = 0.0;
        for pair in line.windows(2) {
            let (a, b) = (pair[0], pair[1]);
            let x_scale = M_PER_DEG * ((a[1] + b[1]) * 0.5).to_radians().dcos();
            let vector = metres(a, b, x_scale);
            let length = norm(vector);
            if length <= 1e-6 {
                continue;
            }
            let position = self.segments.len();
            self.segments.push(Segment { source, start: a, vector, x_scale, length, station });
            station += length;
            let (x0, y0) = cell(a[0].min(b[0]) - SEARCH_LON_DEG, a[1].min(b[1]) - SEARCH_LAT_DEG);
            let (x1, y1) = cell(a[0].max(b[0]) + SEARCH_LON_DEG, a[1].max(b[1]) + SEARCH_LAT_DEG);
            if (x1 - x0 + 1) * (y1 - y0 + 1) > 256 {
                self.long_segments.push(position);
            } else {
                for x in x0..=x1 {
                    for y in y0..=y1 {
                        self.cells.entry((x, y)).or_default().push(position);
                    }
                }
            }
        }
    }

    fn find(&self, p: Point, a: Point, b: Point, offsets: [f64; 3]) -> [Option<Hit>; 3] {
        let mut wins = [None, None, None];
        let mut other = [None, None, None];
        let candidates = self.cells.get(&cell(p[0], p[1])).into_iter().flatten();
        for &j in candidates.chain(&self.long_segments) {
            let seg = self.segments[j];
            let direction = metres(a, b, seg.x_scale);
            let direction_length = norm(direction);
            if direction_length <= 1e-6 {
                continue;
            }
            let match_dot = dot(direction, seg.vector) / (direction_length * seg.length);
            if match_dot.abs() < MIN_DOT {
                continue;
            }
            let forward = match_dot > 0.0;
            let role = if forward { self.styles[seg.source].side } else { -self.styles[seg.source].side };
            let slot = (role + 1) as usize;
            let lateral = offsets[slot] / direction_length;
            let at_centre = metres(seg.start, p, seg.x_scale);
            let v = [at_centre[0] - direction[1] * lateral, at_centre[1] + direction[0] * lateral];
            let t = dot(v, seg.vector) / seg.length.sq();
            // Don't extend paint beyond the measured line (up to a rounding
            // margin at endpoints coinciding with the generated road's ends).
            if t < -0.25 / seg.length || t > 1.0 + 0.25 / seg.length {
                continue;
            }
            let t = t.clamp(0.0, 1.0);
            let distance = norm([v[0] - t * seg.vector[0], v[1] - t * seg.vector[1]]);
            if distance > MATCH_M {
                continue;
            }
            let hit = Hit {
                source: seg.source, forward, station: seg.station + t * seg.length,
                score: distance + (1.0 - match_dot.abs()) * 6.0,
            };
            top_hits(hit, &mut wins[slot], &mut other[slot]);
        }
        for (best, secondary) in wins.iter_mut().zip(other) {
            if best.zip(secondary).is_some_and(|(a, b)| b.score - a.score <= AMBIGUITY_M) {
                *best = None;
            }
        }
        wins
    }
}

#[derive(Clone, Copy)]
struct Hit {
    source: usize,
    forward: bool,
    station: f64,
    score: f64,
}

fn top_hits(hit: Hit, best: &mut Option<Hit>, secondary: &mut Option<Hit>) {
    let Some(current) = *best else {
        *best = Some(hit);
        return;
    };
    if current.source == hit.source {
        if hit.score < current.score {
            *best = Some(hit);
        }
    } else if hit.score < current.score {
        *secondary = Some(current);
        *best = Some(hit);
    } else if secondary.is_none_or(|old| hit.score < old.score) {
        *secondary = Some(hit);
    }
}

#[pyfunction]
pub fn nvdb99_index(pages: Vec<Bound<'_, PyBytes>>) -> PyResult<Nvdb99Index> {
    let mut index = Nvdb99Index {
        styles: Vec::new(), segments: Vec::new(), cells: HashMap::new(), long_segments: Vec::new(),
    };
    let mut seen = HashSet::new();
    for body in pages {
        let doc = page(body.as_bytes())?;
        for obj in doc["objekter"].as_array().into_iter().flatten() {
            let geometry = &obj["geometri"];
            if geometry["srid"].as_u64() != Some(4326) {
                continue;
            }
            let (Some(id), Some(wkt), Some(style)) =
                (obj["id"].as_u64(), geometry["wkt"].as_str(), classify(obj))
            else {
                continue;
            };
            if !seen.insert((id, style.side, wkt.to_owned())) {
                continue;
            }
            if let Some(lines) = parse_wkt(wkt) {
                for line in lines {
                    index.add_line(style, &line);
                }
            }
        }
    }
    Ok(index)
}

type Paint<'py> = (i8, f64, f64, f64, f64, Bound<'py, PyArray2<f64>>);

#[pyfunction]
pub fn nvdb99_match<'py>(
    py: Python<'py>,
    index: PyRef<'py, Nvdb99Index>,
    xyz: PyReadonlyArray2<'py, f64>,
    lonlat: PyReadonlyArray2<'py, f64>,
    widths: PyReadonlyArray1<'py, f64>,
    left_inset: f64,
    right_inset: f64,
) -> PyResult<Vec<Paint<'py>>> {
    let (xyz, ll, widths) = (xyz.as_array(), lonlat.as_array(), widths.as_array());
    let n = xyz.nrows();
    if xyz.ncols() != 3 || ll.dim() != (n, 2) || (widths.len() != 1 && widths.len() != n) {
        return Err(PyValueError::new_err("invalid NVDB marking inputs"));
    }
    let mut output = Vec::new();
    if n < 2
        || n > MAX_SAMPLES
        || !xyz.iter().chain(widths.iter()).all(|x| x.is_finite())
        || !ll.rows().into_iter().all(|p| norway_xy(p[0], p[1]))
        || widths.iter().any(|&w| w < 4.0)
        || !left_inset.is_finite()
        || !right_inset.is_finite()
        || index.segments.is_empty()
    {
        return Ok(output);
    }
    let p = |i| [ll[[i, 0]], ll[[i, 1]]];
    let width_at = |i| widths[if widths.len() == 1 { 0 } else { i }];
    let mix = |a: Point, b: Point, t: f64| [a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])];
    let mut track: [Option<Hit>; 3] = [None; 3];
    let mut first: [Option<Hit>; 3] = [None; 3];
    let mut steps = 0usize;
    for i in 0..n - 1 {
        let length = (xyz[[i + 1, 0]] - xyz[[i, 0]]).dhypot(xyz[[i + 1, 1]] - xyz[[i, 1]]);
        if length <= 1e-6 {
            continue;
        }
        let cuts = (length / SAMPLE_M).ceil() as usize;
        if steps.saturating_add(cuts).saturating_add(1) > MAX_SAMPLES {
            return Ok(output);
        }
        let (a, b) = (p(i), p(i + 1));
        for j in 0..=cuts {
            let t = j as f64 / cuts as f64;
            let half = 0.5 * (width_at(i) + t * (width_at(i + 1) - width_at(i)));
            let offsets = [-(half - right_inset).max(0.1), 0.0, (half - left_inset).max(0.1)];
            let hits = index.find(mix(a, b, t), a, b, offsets);
            if steps == 0 {
                track = hits;
                first = hits;
            } else {
                for (current, hit) in track.iter_mut().zip(hits) {
                    *current = current.zip(hit).and_then(|(previous, now)| {
                        let delta = now.station - previous.station;
                        (previous.source == now.source
                            && previous.forward == now.forward
                            && delta.abs() <= 2.0 * SAMPLE_M
                            && if now.forward { delta >= -0.5 } else { delta <= 0.5 })
                            .then_some(now)
                    });
                }
            }
            steps += 1;
            if track.iter().all(Option::is_none) {
                return Ok(output);
            }
        }
    }
    for (slot, matched) in track.into_iter().enumerate() {
        let Some(hit) = matched.and(first[slot]) else { continue };
        let style = index.styles[hit.source];
        let role = slot as i8 - 1;
        if role == 0 && widths.iter().any(|&w| w < 5.5) {
            continue;
        }
        let double = style.second.is_some();
        let mut patterns = [Some(style.first), style.second];
        if double && !hit.forward {
            patterns.reverse();
        }
        for (stripe, pattern) in patterns.into_iter().enumerate() {
            let Some(pattern) = pattern else { continue };
            let (dash, gap) = pattern.lengths();
            let phase = if hit.forward { hit.station } else { dash - hit.station };
            let mut points: Vec<Point> = xyz.rows().into_iter().map(|row| [row[0], row[1]]).collect();
            let mut offsets = vec![0.0];
            if role != 0 {
                let inset = if role > 0 { left_inset } else { right_inset };
                offsets = widths.iter().map(|w| f64::from(role) * (w / 2.0 - inset).max(0.1)).collect();
            } else if double {
                // 10 cm clear between the measured stripes.
                offsets[0] = (0.5 - stripe as f64) * (0.10 + style.width);
            }
            tilecuts::offset_xy(&mut points, &offsets);
            let mut line = xyz.to_owned();
            for (i, q) in points.into_iter().enumerate() {
                line[[i, 0]] = q[0];
                line[[i, 1]] = q[1];
            }
            output.push((role, style.width, dash, gap, phase, line.into_pyarray(py)));
        }
    }
    Ok(output)
}
