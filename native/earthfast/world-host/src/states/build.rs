//! Compile the bundled public domain Census polygons in source order.
//! Each row groups the edges that can cross a ray in 1/16 degree of latitude.
//! Store each vertex once, with an index to the first point of each edge.
use serde_json::Value;
use std::{env, fs, path::PathBuf};
#[path = "grid.rs"]
mod grid;
use grid::{band, ROWS, SCALE};

fn point(v: &Value) -> [i32; 2] {
    std::array::from_fn(|i| {
        let degrees = v[i].as_f64().unwrap();
        let fixed = (degrees * SCALE).round() as i32;
        assert_eq!(
            f64::from(fixed) / SCALE,
            degrees,
            "Census precision changed"
        );
        fixed
    })
}

pub struct Builder {
    rows: Vec<Vec<u8>>,
    points: Vec<u8>,
}

impl Builder {
    pub fn new() -> Self {
        Self {
            rows: vec![vec![]; ROWS],
            points: vec![],
        }
    }
    pub fn polygon(&mut self, code: [u8; 2], rings: &Value) {
        let rings = rings.as_array().unwrap();
        let outer = rings[0].as_array().unwrap();
        let [mut left, mut low] = point(&outer[0]);
        let (mut right, mut high) = (left, low);
        for p in outer {
            let [x, y] = point(p);
            left = left.min(x);
            right = right.max(x);
            low = low.min(y);
            high = high.max(y);
        }
        let base = band(f64::from(low) / SCALE);
        let top = band(f64::from(high) / SCALE);
        let mut spans = vec![Vec::new(); top + 1 - base];
        for ring in rings {
            let points = ring.as_array().unwrap();
            assert_eq!(points.first(), points.last(), "unclosed Census ring");
            let mut prev = None;
            for p in points {
                let [x, y] = point(p);
                if let Some(ay) = prev {
                    if ay != y {
                        let a = band(f64::from(ay) / SCALE);
                        let b = band(f64::from(y) / SCALE);
                        let index = u32::try_from(self.points.len() / 8 - 1).unwrap();
                        for row in &mut spans[a.min(b) - base..=a.max(b) - base] {
                            row.push(index);
                        }
                    }
                }
                self.points.extend(x.to_le_bytes());
                self.points.extend(y.to_le_bytes());
                prev = Some(y);
            }
        }
        for (row, indices) in self.rows[base..=top].iter_mut().zip(spans) {
            if indices.is_empty() {
                continue;
            }
            row.extend(code);
            row.extend(u16::try_from(indices.len()).unwrap().to_le_bytes());
            row.extend(left.to_le_bytes());
            row.extend(right.to_le_bytes());
            for i in indices {
                row.extend(i.to_le_bytes());
            }
        }
    }

    pub fn finish(self) -> [Vec<u8>; 3] {
        let mut offsets = Vec::with_capacity((ROWS + 1) * 4);
        let mut edges = Vec::new();
        offsets.extend(0u32.to_le_bytes());
        for row in self.rows {
            edges.extend(row);
            offsets.extend(u32::try_from(edges.len()).unwrap().to_le_bytes());
        }
        [offsets, edges, self.points]
    }
}

pub fn build() {
    const PATH: &str = "../../../server/sign_states.geojson";
    println!("cargo:rerun-if-changed={PATH}");
    println!("cargo:rerun-if-changed=src/states/build.rs");
    println!("cargo:rerun-if-changed=src/states/grid.rs");
    let data: Value = serde_json::from_slice(&fs::read(PATH).unwrap()).unwrap();
    let mut index = Builder::new();
    for feature in data["features"].as_array().unwrap() {
        let code = feature["properties"]["STUSAB"]
            .as_str()
            .unwrap()
            .as_bytes()
            .try_into()
            .unwrap();
        let g = &feature["geometry"];
        let coords = &g["coordinates"];
        match g["type"].as_str().unwrap() {
            "Polygon" => index.polygon(code, coords),
            "MultiPolygon" => {
                for polygon in coords.as_array().unwrap() {
                    index.polygon(code, polygon);
                }
            }
            _ => panic!("expected Census polygons"),
        }
    }
    let dir = PathBuf::from(env::var_os("OUT_DIR").unwrap());
    for (name, bytes) in ["states-rows", "states-edges", "states-points"]
        .into_iter()
        .zip(index.finish())
    {
        fs::write(dir.join(name), bytes).unwrap();
    }
}
