//! Ordered, unshared vertices for guide signs and their supports.
//! The caller can append a batch to an existing mesh without renumbering it.
use std::f64::consts::{PI, TAU};
pub type Point = [f64; 3];
pub type Pair = (f64, f64);
pub type Face = (usize, usize, usize);
pub const UV: [Pair; 4] = [(0., 0.), (1., 0.), (1., 1.), (0., 1.)];

#[derive(Clone, Copy)]
pub struct Frame {
    pub centre: Point,
    pub face: Point,
    pub right: Point,
    pub origin: Point,
}

#[derive(Default)]
pub struct Batch {
    pub points: Vec<Point>,
    pub triangles: Vec<Face>,
    pub uv: Vec<Pair>,
    pub materials: Vec<i64>,
}

pub struct Mesh {
    frame: Frame,
    base: usize,
    pub batch: Batch,
}

// Include both endpoints of each quadrant, even for a zero radius.
pub fn outline(width: f64, bottom: f64, height: f64, radius: f64, offset: f64) -> [Pair; 28] {
    let y = width / 2. - radius;
    let lo = bottom + radius;
    let hi = bottom + height - radius;
    let corners = [(y, lo), (y, hi), (-y, hi), (-y, lo)];
    std::array::from_fn(|i| {
        let (y, z) = corners[i / 7];
        let angle = ((i / 7) as f64 * 90. - 90. + (i % 7) as f64 * 15.) * (PI / 180.);
        (
            offset + y + radius * libm::cos(angle),
            z + radius * libm::sin(angle),
        )
    })
}
fn at(x: f64, (y, z): Pair) -> Point {
    [x, y, z]
}
fn cross([a, b, c]: Point, [x, y, z]: Point) -> Point {
    [b * z - c * y, c * x - a * z, a * y - b * x]
}
fn length([x, y, z]: Point) -> f64 {
    (x * x + y * y + z * z).sqrt()
}
fn add(a: Point, b: Point) -> Point {
    std::array::from_fn(|k| a[k] + b[k])
}

impl Mesh {
    pub fn new(frame: Frame, base: usize) -> Self {
        Self {
            frame,
            base,
            batch: Batch::default(),
        }
    }
    fn vertices(&mut self, points: &[Point]) -> usize {
        let i = self.base + self.batch.points.len();
        let f = self.frame;
        self.batch.points.extend(points.iter().map(|&[x, y, z]| {
            let lift = [0., 0., z];
            std::array::from_fn(|k| {
                f.centre[k] + x * f.face[k] + y * f.right[k] + lift[k] - f.origin[k]
            })
        }));
        i
    }
    pub fn triangle(&mut self, points: [Point; 3], material: i64, uv: [Pair; 3]) {
        let i = self.vertices(&points);
        self.batch.triangles.push((i, i + 1, i + 2));
        self.batch.materials.push(material);
        self.batch.uv.extend(uv);
    }
    pub fn quad(&mut self, points: [Point; 4], material: i64, uv: [Pair; 4]) {
        let i = self.vertices(&points);
        self.batch
            .triangles
            .extend([(i, i + 1, i + 2), (i, i + 2, i + 3)]);
        self.batch.materials.extend([material; 2]);
        self.batch.uv.extend(uv);
    }
    pub fn cuboid(&mut self, [x, y, z]: Point, [a, b, c]: Point, material: i64) {
        for p in [
            [[x, y, z], [x, y, c], [x, b, c], [x, b, z]],
            [[a, y, z], [a, b, z], [a, b, c], [a, y, c]],
            [[x, y, z], [a, y, z], [a, y, c], [x, y, c]],
            [[x, b, z], [x, b, c], [a, b, c], [a, b, z]],
            [[x, y, z], [x, b, z], [a, b, z], [a, y, z]],
            [[x, y, c], [a, y, c], [a, b, c], [x, b, c]],
        ] {
            self.quad(p, material, UV);
        }
    }
    pub fn rectangle(
        &mut self,
        width: f64,
        bottom: f64,
        height: f64,
        depth: f64,
        material: i64,
        offset: f64,
    ) {
        let (a, b) = (offset - width / 2., offset + width / 2.);
        let top = bottom + height;
        self.quad(
            [
                [depth, a, bottom],
                [depth, b, bottom],
                [depth, b, top],
                [depth, a, top],
            ],
            material,
            UV,
        );
    }
    fn fan(&mut self, ring: &[Pair; 28], depth: f64, material: i64, reverse: bool) {
        for pair in ring[1..].windows(2) {
            let mut p = [ring[0], pair[0], pair[1]];
            if reverse {
                p.swap(1, 2);
            }
            self.triangle(p.map(|v| at(depth, v)), material, [(0., 0.); 3]);
        }
    }
    pub fn rounded(
        &mut self,
        ring: &[Pair; 28],
        depth: f64,
        material: i64,
        back: bool,
        front: bool,
    ) {
        if front {
            self.fan(ring, depth, material, false);
        }
        if back {
            for i in 0..ring.len() {
                let (a, b) = (ring[i], ring[(i + 1) % ring.len()]);
                self.quad(
                    [at(-0.04, a), at(-0.04, b), at(depth, b), at(depth, a)],
                    material,
                    UV,
                );
            }
            self.fan(ring, -0.04, material, true);
        }
    }
    pub fn panel(&mut self, width: f64, bottom: f64, height: f64, material: i64, offset: f64) {
        // One tessellated surface prevents z-fighting at driving distance.
        let mut outer = outline(width, bottom, height, 0.16, offset);
        self.rounded(&outer, 0.05, 2, true, false);
        for (margin, radius, colour) in [(0.06, 0.12, material), (0.12, 0.08, 1)] {
            let inner = outline(
                width - 2. * margin,
                bottom + margin,
                height - 2. * margin,
                radius,
                offset,
            );
            for i in 0..outer.len() {
                let j = (i + 1) % outer.len();
                self.quad(
                    [outer[i], outer[j], inner[j], inner[i]].map(|p| at(0.05, p)),
                    colour,
                    UV,
                );
            }
            outer = inner;
        }
        self.fan(&outer, 0.05, material, false);
    }
    pub fn bar(&mut self, a: Point, b: Point, radius: f64) {
        let axis: Point = std::array::from_fn(|i| b[i] - a[i]);
        let norm = length(axis);
        if norm < 1e-6 {
            return;
        }
        let axis = axis.map(|x| x / norm);
        let up = if axis[2].abs() < 0.9 {
            [0., 0., 1.]
        } else {
            [1., 0., 0.]
        };
        let u = cross(axis, up);
        let norm = length(u);
        let u = u.map(|x| x / norm);
        let v = cross(axis, u);
        // Evaluate the last angle too. sin(2π) differs from sin(0).
        let mut p = [0.; 3];
        for i in 0..=6 {
            let t = if i == 6 {
                TAU
            } else {
                i as f64 * (2. * PI / 6.)
            };
            let (c, s) = (libm::cos(t), libm::sin(t));
            let q = std::array::from_fn(|k| radius * (u[k] * c + v[k] * s));
            if i > 0 {
                self.quad([add(a, p), add(a, q), add(b, q), add(b, p)], 2, UV);
            }
            p = q;
        }
    }
    pub fn gantry(
        &mut self,
        [left, right]: [f64; 2],
        bases: &[f64],
        beam: f64,
    ) -> Result<(), &'static str> {
        let span = right - left;
        let steps = (span / 1.8).ceil().max(1.) as usize;
        if !span.is_finite() || steps > usize::MAX / 120 - 2 {
            return Err("invalid gantry span");
        }
        self.batch
            .points
            .try_reserve_exact(steps * 120 + 168)
            .map_err(|_| "gantry too large")?;
        for (y, base) in [left, right].into_iter().zip(bases) {
            self.cuboid(
                [-0.85, y - 0.18, base - self.frame.centre[2] - 0.15],
                [-0.49, y + 0.18, beam + 0.4],
                2,
            );
        }
        let (lo, hi) = (beam - 0.4, beam + 0.4);
        for x in [-0.55, -1.15] {
            for z in [lo, hi] {
                self.bar([x, left, z], [x, right, z], 0.09);
            }
        }
        let step = span / steps as f64;
        let mut a = left;
        for i in 1..=steps {
            let b = if i == steps {
                right
            } else {
                left + i as f64 * step
            };
            for x in [-0.55, -1.15] {
                self.bar([x, a, lo], [x, b, hi], 0.06);
                self.bar([x, a, hi], [x, b, lo], 0.06);
            }
            self.bar([-0.55, a, hi], [-1.15, a, hi], 0.06);
            a = b;
        }
        self.bar([-0.55, right, hi], [-1.15, right, hi], 0.06);
        Ok(())
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    fn mesh() -> Mesh {
        Mesh::new(
            Frame {
                centre: [4., 1., 2.],
                face: [1., 0., 0.],
                right: [0., 1., 0.],
                origin: [3., 2., 2.],
            },
            7,
        )
    }
    #[test]
    fn panel_layers() {
        let mut m = mesh();
        m.panel(5., 1., 3., 4, -0.3);
        let b = m.batch;
        assert_eq!(b.points.len(), 492);
        assert_eq!(b.uv.len(), 492);
        assert_eq!(b.triangles[0], (7, 8, 9));
        assert_eq!(b.triangles.last(), Some(&(496, 497, 498)));
        assert_eq!(
            b.materials,
            [vec![2; 82], vec![4; 56], vec![1; 56], vec![4; 26]].concat()
        );
    }
    #[test]
    fn bar_cutoff_and_steep_axis() {
        let mut m = mesh();
        m.bar([0.; 3], [0., 0., 9e-7], 1.);
        assert!(m.batch.points.is_empty());
        m.bar([0.; 3], [0., 0., 1e-6], 1.);
        assert_eq!(m.batch.points[0], [1., 0., 0.]);
        assert_eq!(m.batch.triangles.len(), 12);
    }
    #[test]
    fn station_threshold() {
        for (span, n) in [(-2., 1), (1.8, 1), (1.8000000000000003, 2)] {
            let mut m = mesh();
            m.gantry([0., span], &[0., 1.], 7.).unwrap();
            assert_eq!(m.batch.triangles.len(), 24 + 12 * (5 + 5 * n));
        }
        assert!(mesh().gantry([0., f64::INFINITY], &[], 0.).is_err());
    }
}
