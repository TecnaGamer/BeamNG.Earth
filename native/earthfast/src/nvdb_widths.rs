//! NVDB carriageway width decoding and conservative matching to road geometry.
use crate::dm::Dm;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use serde_json::Value;
use std::collections::HashMap;

const GRID_M: f64 = 32.0;
const M_PER_DEG: f64 = 111_320.0;
const MATCH_M: f64 = 3.25;

type Point = [f64; 2];
type Bucket = (i32, i32);

fn sub(a: Point, b: Point) -> Point {
    [a[0] - b[0], a[1] - b[1]]
}

fn dot(a: Point, b: Point) -> f64 {
    a[0] * b[0] + a[1] * b[1]
}

fn along(at: Point, d: Point, t: f64) -> Point {
    [at[0] + t * d[0], at[1] + t * d[1]]
}

fn bucket(p: Point) -> Bucket {
    ((p[0] / GRID_M).floor() as i32, (p[1] / GRID_M).floor() as i32)
}

struct Segment {
    start: Point,
    delta: Point,
    len: f64,
    width: f64,
    historical: bool,
}

fn wkt_line(p: &str) -> Option<Vec<Point>> {
    p.trim_matches(|c: char| c.is_ascii_whitespace() || c == '(' || c == ')')
        .split(',')
        .map(|coord| {
            // EPSG:4326 geometry from NVDB is latitude, longitude.
            let mut vals = coord.split_ascii_whitespace();
            let lat: f64 = vals.next()?.parse().ok()?;
            let lon: f64 = vals.next()?.parse().ok()?;
            ((57.0..=72.0).contains(&lat) && (3.0..=33.0).contains(&lon)).then_some([lon, lat])
        })
        .collect()
}

fn wkt_lines(wkt: &str) -> impl Iterator<Item = Vec<Point>> + '_ {
    let (kind, body) = wkt.split_once('(').unwrap_or(("", ""));
    let count = match kind.trim().strip_suffix(" Z").unwrap_or(kind.trim()) {
        "LINESTRING" => 1,
        "MULTILINESTRING" => usize::MAX,
        _ => 0,
    };
    body.split(')').take(count).filter_map(|part| wkt_line(part.trim_start().trim_start_matches(',')))
}

fn read_width(row: &Value) -> Option<f64> {
    // Dekkebredde is the paved width. Vegbredde includes unpaved shoulders.
    let names = ["dekkebredde", "dekkebredde, gj.snitt", "dekkebredde, gjennomsnitt"];
    let properties = row["egenskaper"].as_array()?;
    names.iter().find_map(|name| {
        let raw = &properties.iter().find(|p| {
            p["navn"].as_str().is_some_and(|s| s.trim().to_lowercase() == *name)
        })?["verdi"];
        let width = raw.as_f64().or_else(|| raw.as_str()?.trim().replace(',', ".").parse().ok())?;
        (2.5..=15.0).contains(&width).then_some(width)
    })
}

fn read_page(body: &[u8]) -> PyResult<(Value, Option<String>)> {
    let response: Value = serde_json::from_slice(body).map_err(|err| PyValueError::new_err(err.to_string()))?;
    let Some(objects) = response["objekter"].as_array() else {
        return Err(PyValueError::new_err("NVDB response is missing its object list"));
    };
    // The NVDB endpoint can advertise a cursor on the terminal empty page.
    if objects.is_empty() {
        return Ok((response, None));
    }
    let next = &response["metadata"]["neste"];
    let cursor = if next.is_null() {
        None
    } else {
        Some(next["start"].as_str().filter(|token| !token.is_empty() && token.len() <= 2048)
            .ok_or_else(|| PyValueError::new_err("Invalid NVDB pagination token"))?.to_owned())
    };
    Ok((response, cursor))
}

#[pyfunction]
fn nvdb_geometry_page_start(body: &[u8]) -> PyResult<Option<String>> {
    read_page(body).map(|(_, cursor)| cursor)
}

#[pyclass(module = "earthfast")]
struct NvdbWidthIndex {
    origin: Point,
    lon_scale: f64,
    buckets: HashMap<Bucket, Vec<usize>>,
    segments: Vec<Segment>,
}

impl NvdbWidthIndex {
    fn project(&self, ll: Point) -> Point {
        [(ll[0] - self.origin[0]) * self.lon_scale, (ll[1] - self.origin[1]) * M_PER_DEG]
    }

    fn add_line(&mut self, points: &[Point], width: f64, historical: bool) {
        for pair in points.windows(2) {
            let start = self.project(pair[0]);
            let delta = sub(self.project(pair[1]), start);
            let len = delta[0].dhypot(delta[1]);
            if !(0.05..=10_000.0).contains(&len) {
                continue;
            }
            let id = self.segments.len();
            self.segments.push(Segment { start, delta, len, width, historical });
            let steps = (len / (GRID_M / 2.0)).ceil() as u32;
            for i in 0..=steps {
                let cell = bucket(along(start, delta, f64::from(i) / f64::from(steps)));
                let ids = self.buckets.entry(cell).or_default();
                if ids.last() != Some(&id) {
                    ids.push(id);
                }
            }
        }
    }

    fn at(&self, pos: Point, unit: Point) -> Option<f64> {
        let (x, y) = bucket(pos);
        let mut candidates = Vec::new();
        for i in x - 1..=x + 1 {
            for j in y - 1..=y + 1 {
                for &id in self.buckets.get(&(i, j)).into_iter().flatten() {
                    let seg = &self.segments[id];
                    let alignment = (dot(seg.delta, unit) / seg.len).abs();
                    if alignment < 0.89 {
                        continue;
                    }
                    let along_m = dot(sub(pos, seg.start), seg.delta) / seg.len;
                    if along_m < -MATCH_M || along_m > seg.len + MATCH_M {
                        continue;
                    }
                    let near = along(seg.start, seg.delta, (along_m / seg.len).clamp(0.0, 1.0));
                    let e = sub(pos, near);
                    let distance = e[0].dhypot(e[1]);
                    if distance <= MATCH_M {
                        candidates.push((seg.historical, distance + (1.0 - alignment) * 4.0, seg.width));
                    }
                }
            }
        }
        let &(historical, score, width) = candidates.iter().min_by(|a, b| {
            a.0.cmp(&b.0).then(a.1.total_cmp(&b.1)).then(a.2.total_cmp(&b.2))
        })?;
        candidates.iter().all(|&(old, near_score, other)| {
            old != historical || near_score > score + 0.8 || (other - width).abs() <= 0.35
        }).then_some(width)
    }

    fn line_width(&self, line: &[Point]) -> Option<f64> {
        let mut sum = 0.0;
        let mut length = 0.0;
        let mut min = f64::INFINITY;
        let mut max = 0.0_f64;
        for pair in line.windows(2) {
            let p = self.project(pair[0]);
            let delta = sub(self.project(pair[1]), p);
            let len = delta[0].dhypot(delta[1]);
            if !(0.05..=10_000.0).contains(&len) {
                if len < 0.05 {
                    continue;
                }
                return None;
            }
            let unit = [delta[0] / len, delta[1] / len];
            let steps = (len / 10.0).ceil() as u32;
            let span = len / f64::from(steps);
            for i in 0..=steps {
                let width = self.at(along(p, delta, f64::from(i) / f64::from(steps)), unit)?;
                let weight = if i == 0 || i == steps { span / 2.0 } else { span };
                min = min.min(width);
                max = max.max(width);
                sum += width * weight;
            }
            length += len;
        }
        // Apply a single width only where the full feature is covered and consistent.
        (length >= 12.0 && max - min <= 0.45).then(|| (sum / length * 100.0).round() / 100.0)
    }
}

#[pymethods]
impl NvdbWidthIndex {
    #[new]
    fn new(lon: f64, lat: f64) -> Self {
        Self { origin: [lon, lat], lon_scale: M_PER_DEG * lat.to_radians().dcos(),
               buckets: HashMap::new(), segments: Vec::new() }
    }

    fn add_page(&mut self, body: &[u8], historical: bool) -> PyResult<Option<String>> {
        let (response, next) = read_page(body)?;
        for row in response["objekter"].as_array().into_iter().flatten() {
            let Some(width) = read_width(row) else { continue };
            let geometry = &row["geometri"];
            if geometry["srid"].as_u64() != Some(4326) {
                continue;
            }
            if let Some(wkt) = geometry["wkt"].as_str() {
                for line in wkt_lines(wkt) {
                    self.add_line(&line, width, historical);
                }
            }
        }
        Ok(next)
    }

    fn widths(&self, py: Python<'_>, lines: Vec<Vec<(f64, f64)>>) -> Vec<Option<f64>> {
        py.detach(|| lines.into_iter().map(|line| {
            let points: Vec<_> = line.into_iter().map(|(lon, lat)| [lon, lat]).collect();
            self.line_width(&points)
        }).collect())
    }
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("NVDB_WIDTHS_ABI", 1)?;           // (this module's interface: nvdb_widths.ABI)
    m.add_function(wrap_pyfunction!(nvdb_geometry_page_start, m)?)?;
    m.add_class::<NvdbWidthIndex>()
}
