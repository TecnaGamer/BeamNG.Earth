//! Static traffic vehicles in the renderer's coordinate system.
//! Callers own library lookup, source parsing, and storage.
pub type XYZ = [f64; 3];

/// TSStatic has neither vehicle paint palettes nor electrics glow maps.
pub fn material(name: &str, known: bool) -> &str {
    if matches!(
        name,
        "traffic_paint" | "traffic_paint_trim" | "am5eu2" | "am5eunew1" | "am5jp2"
    ) {
        "bne_auto_body"
    } else if known {
        name
    } else if ["tail", "brake", "chmsl", "rearlights"]
        .iter()
        .any(|s| name.contains(s))
    {
        "bne_auto_tail"
    } else if ["beam", "headlight", "drl", "frontlights"]
        .iter()
        .any(|s| name.contains(s))
    {
        "bne_auto_white"
    } else {
        "bne_auto_trim"
    }
}

#[derive(Clone, Copy)]
pub struct Pose {
    pub translation: XYZ,
    pub scale: XYZ,
    pub direction: f64,
}
impl Pose {
    /// Validate the pose before the host opens the mesh. BeamNG vehicles
    /// face -Y. The local traffic renderer faces +Y.
    pub fn new(mut pos: XYZ, scale: XYZ, [rx, ry, rz]: XYZ, hub: Option<XYZ>) -> Option<Self> {
        if rx != 0. || ry != 0. || !(rz == 0. || rz.abs() == 180.) {
            return None;
        }
        if let Some([x, y, z]) = hub {
            // A centred part belongs to neither side, including negative zero.
            let side = if pos[0] == 0. { 0. } else { pos[0].signum() };
            pos[0] += side * x;
            pos[1] += y;
            pos[2] += z;
        }
        Some(Self {
            translation: [-pos[0], -pos[1], pos[2]],
            scale,
            direction: if rz == 0. { -1. } else { 1. },
        })
    }
    fn turn(self, [x, y, z]: XYZ) -> XYZ {
        [x * self.direction, y * self.direction, z]
    }
    fn place(self, p: XYZ) -> XYZ {
        let q = self.turn(std::array::from_fn(|i| p[i] * self.scale[i]));
        std::array::from_fn(|i| q[i] + self.translation[i])
    }
}

pub struct Part<'a> {
    pub pose: Pose,
    pub positions: &'a [XYZ],
    pub normals: &'a [XYZ],
}
pub struct Mesh {
    pub positions: Vec<XYZ>,
    pub normals: Vec<XYZ>,
    /// Only the wheels need separate vertices for the complete car.
    pub mounted: Option<Vec<XYZ>>,
}
pub struct Vehicle {
    /// Body, front axle, rear axle, each in source order.
    pub groups: [Vec<Mesh>; 3],
    pub length: f64,
    pub width: f64,
    /// For each axle, the rounded forward coordinate and radius in metres.
    pub wheels: [[f64; 2]; 2],
}
#[derive(Debug, PartialEq)]
pub enum Error {
    Incomplete,
    Empty,
    EmptyWheel,
    Dimensions(XYZ),
    Wheels,
}

struct Bounds {
    lo: XYZ,
    hi: XYZ,
}
impl Bounds {
    fn include(&mut self, p: XYZ) {
        for (i, x) in p.into_iter().enumerate() {
            if x.is_nan() || x <= self.lo[i] {
                self.lo[i] = x;
            }
            if x.is_nan() || x >= self.hi[i] {
                self.hi[i] = x;
            }
        }
    }
    fn span(&self) -> XYZ {
        std::array::from_fn(|i| self.hi[i] - self.lo[i])
    }
}

fn transform(parts: &[Part<'_>]) -> Result<(Vec<Mesh>, Bounds), Error> {
    let mut bounds = Bounds {
        lo: [f64::INFINITY; 3],
        hi: [f64::NEG_INFINITY; 3],
    };
    let mut meshes = Vec::with_capacity(parts.len());
    let mut any = false;
    for part in parts {
        let positions = part
            .positions
            .iter()
            .map(|&p| {
                let v = part.pose.place(p);
                bounds.include(v);
                v
            })
            .collect();
        any |= !part.positions.is_empty();
        let normals = part.normals.iter().map(|&n| part.pose.turn(n)).collect();
        meshes.push(Mesh {
            positions,
            normals,
            mounted: None,
        });
    }
    if !any {
        return Err(Error::Empty);
    }
    Ok((meshes, bounds))
}

// Round the exact binary input to decimal, ties to even. Scaling by a
// power of ten first can change which side of a tie the value is on.
fn rounded(value: f64, digits: usize) -> f64 {
    format!("{value:.digits$}")
        .parse()
        .expect("formatted float")
}
fn subtract(a: XYZ, b: XYZ) -> XYZ {
    std::array::from_fn(|i| a[i] - b[i])
}

pub fn assemble(groups: [&[Part<'_>]; 3], hubs: [XYZ; 2]) -> Result<Vehicle, Error> {
    if groups.iter().any(|group| group.is_empty()) {
        return Err(Error::Incomplete);
    }
    let (mut body, bounds) = transform(groups[0])?;
    let [width, length, _] = bounds.span();
    if !(3. < length && length < 7. && 1.3 < width && width < 3. && bounds.hi[2] < 4.) {
        return Err(Error::Dimensions(bounds.span()));
    }
    let centre = [0., (bounds.hi[1] + bounds.lo[1]) / 2., 0.];
    for mesh in &mut body {
        for v in &mut mesh.positions {
            *v = subtract(*v, centre);
        }
    }
    let mut car = Vehicle {
        groups: [body, Vec::new(), Vec::new()],
        length: rounded(length, 3),
        width: rounded(width, 3),
        wheels: [[0.; 2]; 2],
    };
    for (i, [_, y, z]) in hubs.into_iter().enumerate() {
        let (mut wheels, bounds) = transform(groups[i + 1]).map_err(|_| Error::EmptyWheel)?;
        let [span, _, height] = bounds.span();
        let radius = height / 2.;
        if !(0.2 < radius && radius < 0.55 && 1.1 < span && span < 2.6) {
            return Err(Error::Wheels);
        }
        let hub = [0., -y, z];
        let forward = rounded(hub[1] - centre[1], 4);
        car.wheels[i] = [forward, rounded(radius, 4)];
        for mesh in &mut wheels {
            // As in the manifest writer, forward is rounded before use.
            // The wheel rests on its unrounded radius.
            let mut mounted = Vec::with_capacity(mesh.positions.len());
            for v in &mut mesh.positions {
                *v = subtract(*v, hub);
                mounted.push(subtract(*v, [0., -forward, -radius]));
            }
            mesh.mounted = Some(mounted);
        }
        car.groups[i + 1] = wheels;
    }
    Ok(car)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn paint_precedes_known_and_rear_precedes_front() {
        assert_eq!(material("am5eu2", true), "bne_auto_body");
        assert_eq!(material("red_brake_beam", true), "red_brake_beam");
        assert_eq!(material("red_brake_beam", false), "bne_auto_tail");
        assert_eq!(material("ランプ_drl", false), "bne_auto_white");
        assert_eq!(material("BEAM", false), "bne_auto_trim");
    }
    #[test]
    fn centre_has_no_side_and_half_turn_preserves_normals() {
        let p = Pose::new(
            [-0., 0., 0.],
            [2.; 3],
            [0., 0., -180.],
            Some([0.7, 1., 0.3]),
        )
        .unwrap();
        assert_eq!(p.place([1., 0., 0.]), [2., -1., 0.3]);
        assert_eq!(p.turn([1., 0., 0.]), [1., 0., 0.]);
        assert!(Pose::new([0.; 3], [1.; 3], [0., 1., 0.], None).is_none());
    }
    #[test]
    fn decimal_rounding_is_not_scaled_binary_rounding() {
        assert_eq!(rounded(2.675, 2), 2.67);
        assert_eq!(rounded(0.0625, 3), 0.062);
        assert_eq!(rounded(-0.00001, 4).to_bits(), (-0.0f64).to_bits());
    }
    #[test]
    fn centred_body_and_separate_wheel_positions() {
        let make = |positions| Part {
            pose: Pose::new([0.; 3], [1.; 3], [0.; 3], None).unwrap(),
            positions,
            normals: &[],
        };
        let body = [make(&[[-1., -1., 0.], [1., 3., 1.]])];
        let axle = [make(&[[-0.8, 0., 0.], [0.8, 0., 0.66666]])];
        let car = assemble([&body, &axle, &axle], [[0., -1., 0.], [0., 1., 0.]]).unwrap();
        assert_eq!(car.groups[0][0].positions[0], [1., 2., 0.]);
        assert_eq!(car.wheels, [[2., 0.3333], [0., 0.3333]]);
        assert_eq!(
            car.groups[1][0].mounted.as_ref().unwrap()[0],
            [0.8, 1., 0.33333]
        );
        assert_eq!(car.groups[1][0].positions[0], [0.8, -1., 0.]);
        assert!(matches!(
            assemble([&body, &[], &axle], [[0.; 3]; 2]),
            Err(Error::Incomplete)
        ));
        assert!(matches!(
            assemble([&body, &[make(&[[0.; 3]])], &axle], [[0.; 3]; 2]),
            Err(Error::Wheels)
        ));
    }
}
