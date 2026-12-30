//! Overhead sign layout in metres. Terrain and pavement queries belong to the caller.
pub type Point = [f64; 2];
pub type Size = (f64, f64);

pub fn dimensions(longest: f64, names: usize, symbols: usize, direction: Option<f64>) -> Size {
    let mut header = symbols as f64 * 1.35;
    if let Some(width) = direction {
        header += width + 0.3;
    }
    (
        (longest + 0.9).max(header + 0.8).clamp(5.8, 10.0),
        3.7 + names.saturating_sub(1) as f64 * 0.88,
    )
}

pub fn road_edge(travel: Point, start: Point, end: Point, t: f64, width: f64) -> (Point, f64) {
    let right = [travel[1], -travel[0]];
    let cross = |i: usize| start[i] * (1.0 - t) + end[i] * t;
    let edge = (cross(0) * right[0] + cross(1) * right[1]).abs() * width / 2.0;
    (right, edge)
}

pub struct Layout {
    /// Lateral offset and final height, in input order.
    pub panels: Vec<(f64, f64)>,
    pub reach: f64,
    /// The edge wins ties. The current host preserves its coordinate scalar type.
    pub edge_limited: bool,
}

// Match Python's compensated sum of floating-point widths before adding gaps.
// The subsequent cursor steps, by contrast, are ordinary additions.
fn total_width(boards: &[Size]) -> f64 {
    let (mut sum, mut correction) = (0.0_f64, 0.0_f64);
    for &(width, _) in boards {
        let next = sum + width;
        correction += if sum.abs() >= width.abs() {
            (sum - next) + width
        } else {
            (width - next) + sum
        };
        sum = next;
    }
    if correction != 0.0 && correction.is_finite() {
        sum += correction
    }
    sum + 0.4 * (boards.len() - 1) as f64
}

/// A paired exit has a narrower gap and a common height. Branch boards keep their heights.
pub fn layout(boards: &[Size], exit_side: Option<f64>, edge: f64) -> Option<Layout> {
    let panels = match (boards, exit_side) {
        ([(w, h), (ew, eh)], Some(side)) => {
            let height = h.max(*eh);
            vec![
                (-side * (ew + 0.25) / 2.0, height),
                (side * (w + 0.25) / 2.0, height),
            ]
        }
        (_, Some(_)) | ([], _) => return None,
        ([(_, h)], None) => vec![(0.0, *h)],
        (_, None) => {
            let mut cursor = -total_width(boards) / 2.0;
            boards
                .iter()
                .map(|&(width, height)| {
                    let offset = cursor + width / 2.0;
                    cursor += width + 0.4;
                    (offset, height)
                })
                .collect()
        }
    };
    let extent = panels
        .iter()
        .zip(boards)
        .map(|((offset, _), (w, _))| offset.abs() + w / 2.0)
        .fold(0.0, f64::max);
    let edge_limited = edge + 2.0 >= extent + 1.0;
    Some(Layout {
        panels,
        reach: if edge_limited {
            edge + 2.0
        } else {
            extent + 1.0
        },
        edge_limited,
    })
}

/// Search outward by one metre per rejection. Stop as soon as the host accepts a site.
pub struct Sites {
    centre: Point,
    right: Point,
    offset: f64,
    step: f64,
    remaining: u8,
}
impl Layout {
    pub fn supports(&self, centre: Point, right: Point) -> [Sites; 2] {
        [-1., 1.].map(|step| Sites {
            centre,
            right,
            offset: self.reach * step,
            step,
            remaining: 45,
        })
    }
}
impl Iterator for Sites {
    type Item = (f64, Point);
    fn next(&mut self) -> Option<Self::Item> {
        self.remaining = self.remaining.checked_sub(1)?;
        let offset = self.offset;
        self.offset += self.step;
        Some((
            offset,
            std::array::from_fn(|i| self.centre[i] + self.right[i] * offset),
        ))
    }
}
pub fn span_allowed(left: f64, right: f64) -> bool {
    right - left <= 60.0
}
pub fn bottom(road: f64, bases: Point) -> f64 {
    // Terrain may be missing. Keep the first operand for unordered comparisons,
    // as the host's max() does, including when the road sample is NaN.
    fn higher(a: f64, b: f64) -> f64 {
        if b > a {
            b
        } else {
            a
        }
    }
    higher(road + 6.0, higher(bases[0], bases[1]) + 0.6)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn guide_limits() {
        assert_eq!(dimensions(1., 1, 0, None), (5.8, 3.7));
        assert_eq!(dimensions(22., 3, 0, None), (10., 3.7 + 2. * 0.88));
        assert_eq!(
            dimensions(1., 1, 4, Some(1.5)).0,
            4. * 1.35 + (1.5 + 0.3) + 0.8
        );
    }
    #[test]
    fn left_and_right_exit() {
        for side in [-1., 1.] {
            let plan = layout(&[(7., 3.), (4., 5.)], Some(side), 0.).unwrap();
            assert_eq!(plan.panels, [(-side * 2.125, 5.), (side * 3.625, 5.)]);
            assert!(!plan.edge_limited);
        }
        assert!(layout(&[(1., 2.)], Some(1.), 0.).is_none());
        assert!(layout(&[], None, 0.).is_none());
    }
    #[test]
    fn branches_keep_order_and_heights() {
        let plan = layout(&[(4., 2.), (5., 3.), (6., 4.)], None, 20.).unwrap();
        assert_eq!(plan.panels[0], (-15.8 / 2. + 2., 2.));
        assert_eq!(plan.panels[1], (-15.8 / 2. + 4.4 + 2.5, 3.));
        assert_eq!(plan.panels[2], (-15.8 / 2. + 4.4 + 5.4 + 3., 4.));
        assert_eq!(
            total_width(&[(1e16, 0.), (1., 0.), (1., 0.)]),
            10000000000000002.
        );
    }
    #[test]
    fn supports_stop_at_45_and_move_outward() {
        let (right, edge) = road_edge([1., 0.], [0., 1.], [0., 0.5], 0.5, 16.);
        assert_eq!(edge, 6.);
        let plan = layout(&[(14., 3.)], None, edge).unwrap();
        assert!(plan.edge_limited);
        let [mut a, b] = plan.supports([2., 3.], right);
        assert_eq!(a.next(), Some((-8., [2., 11.])));
        assert_eq!(a.count(), 44);
        assert_eq!(b.last(), Some((52., [2., -49.])));
    }
    #[test]
    fn missing_terrain_keeps_first_sample() {
        assert!(bottom(f64::NAN, [0., 0.]).is_nan());
        assert_eq!(bottom(0., [f64::NAN, 11.]), 6.);
        assert_eq!(bottom(0., [11., f64::NAN]), 11.6);
    }
    #[test]
    fn span_and_vertical_clearance() {
        assert!(span_allowed(-30., 30.));
        assert!(!span_allowed(-30., 30.000001));
        assert_eq!(bottom(5., [0., 2.]), 11.);
        assert_eq!(bottom(1., [9., 3.]), 9.6);
    }
}
