//! Hello's two vertex formats share material marks, but a named rail or
//! tunnel material only belongs in the plain shape.
use std::collections::BTreeSet;

pub const ROAD_NAMES: [&str; 8] = [
    "DECK_SIDE",
    "TRUSS_STEEL",
    "TUNNEL_INNER",
    "TUNNEL_STONE",
    "TUNNEL_STONE_IN",
    "TUNNEL_SOIL",
    "WALL_SCREE",
    "TUNNEL_LIGHT",
];

#[derive(Clone, Copy, Default)]
pub struct Formats {
    pub plain: bool,
    pub extended: bool,
}

pub const PLAIN: Formats = Formats {
    plain: true,
    extended: false,
};
pub const EXTENDED: Formats = Formats {
    plain: false,
    extended: true,
};

#[derive(Default)]
pub struct Materials {
    plain: BTreeSet<String>,
    extended: BTreeSet<String>,
}

impl Materials {
    pub fn add(&mut self, material: &str, formats: Formats) {
        if formats.plain {
            self.plain.insert(material.to_owned());
        }
        if formats.extended {
            self.extended.insert(material.to_owned());
        }
    }

    pub fn named(&mut self, value: &str) {
        if value.starts_with("bne_") && !value.ends_with('_') {
            self.add(value, PLAIN);
        }
    }

    pub fn lists(self) -> (Vec<String>, Vec<String>) {
        (
            self.plain.into_iter().collect(),
            self.extended.into_iter().collect(),
        )
    }
}

pub struct Mesh {
    pub positions: Vec<[f64; 3]>,
    pub triangles: Vec<[i64; 3]>,
    pub materials: Vec<i64>,
    pub uv: Vec<[f64; 2]>,
    pub uv2: Option<Vec<[f64; 2]>>,
    pub colors: Option<Vec<[u8; 4]>>,
}

/// The CDAE encoder expects the three corners in separate contiguous runs,
/// with one material per triangle. Fill only the final arrays.
pub fn mesh(count: usize, extended: bool) -> Option<Mesh> {
    let n = count.checked_mul(3)?;
    let mut positions = Vec::new();
    positions.try_reserve_exact(n).ok()?;
    positions.resize(n, [0.; 3]);
    let mut triangles = Vec::with_capacity(count);
    for i in 0..count {
        let x = i as f64 * 0.1;
        positions[i][0] = x;
        positions[count + i][0] = x + 0.05;
        positions[2 * count + i] = [x, 0.05, 0.];
        triangles.push([i as i64, (i + count) as i64, (i + 2 * count) as i64]);
    }
    Some(Mesh {
        positions,
        triangles,
        materials: (0..count as i64).collect(),
        uv: vec![[0.; 2]; n],
        uv2: extended.then(|| vec![[0.5; 2]; n]),
        colors: extended.then(|| vec![[255; 4]; n]),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn material_union_is_sorted_without_prefixes_or_look_names() {
        let mut m = Materials::default();
        m.add(
            "p",
            Formats {
                plain: true,
                extended: true,
            },
        );
        m.add("q", EXTENDED);
        for name in ["bne_look_", "bne_rail", "other", "bne_rail"] {
            m.named(name);
        }
        let (plain, extended) = m.lists();
        assert_eq!(plain, ["bne_rail", "p"]);
        assert_eq!(extended, ["p", "q"]);
    }

    #[test]
    fn corner_runs_and_material_numbers_are_aligned() {
        let m = mesh(3, true).unwrap();
        assert_eq!(m.triangles, [[0, 3, 6], [1, 4, 7], [2, 5, 8]]);
        assert_eq!(m.positions[5], [0.25, 0., 0.]);
        assert_eq!(m.positions[8], [0.2, 0.05, 0.]);
        assert_eq!(m.materials, [0, 1, 2]);
        assert_eq!(m.uv, [[0.; 2]; 9]);
        assert_eq!(m.uv2.unwrap(), [[0.5; 2]; 9]);
        assert_eq!(m.colors.unwrap(), [[255; 4]; 9]);
        assert!(mesh(0, false).unwrap().uv2.is_none());
        assert!(mesh(usize::MAX, true).is_none());
    }
}
