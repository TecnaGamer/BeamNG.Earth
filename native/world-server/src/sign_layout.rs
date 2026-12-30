//! Ordered guide-sign placement. No record ownership or terrain access is needed here.
pub type Point = [f64; 2];
fn delta(a: Point, b: Point) -> Point {
    [a[0] - b[0], a[1] - b[1]]
}
fn right(a: Point) -> Point {
    [a[1], -a[0]]
}
fn dot(a: Point, b: Point) -> f64 {
    a[0] * b[0] + a[1] * b[1]
}

pub struct Approach {
    pub end: Point,
    pub travel: Point,
    pub before: Point,
    pub label: usize,
}
impl Approach {
    fn related(&self, other: &Self) -> bool {
        let d = delta(self.end, other.end);
        dot(self.travel, other.travel) > 0.98
            && dot(d, d).sqrt() < 25.0
            && dot(delta(self.before, other.before), right(self.travel)).abs() < 3.0
    }
}

/// Inputs are in longest-approach order. Even a duplicate can constrain later
/// members, so retain all geometry until the complete-link groups are fixed.
pub fn groups(rows: &[Approach]) -> Vec<Vec<usize>> {
    let mut groups: Vec<Vec<usize>> = Vec::new();
    for (i, row) in rows.iter().enumerate() {
        if let Some(group) = groups
            .iter_mut()
            .find(|group| group.iter().all(|&j| row.related(&rows[j])))
        {
            group.push(i);
        } else {
            groups.push(vec![i]);
        }
    }
    let mut seen = std::collections::HashSet::new();
    for group in &mut groups {
        seen.clear();
        group.retain(|&i| seen.insert(rows[i].label));
    }
    groups
}

pub fn owns([x0, y0, x1, y1]: [f64; 4], [x, y]: Point) -> bool {
    x0 <= x && x < x1 && y0 <= y && y < y1
}

#[derive(Clone, Copy)]
pub struct Envelope {
    pub centre: Point,
    pub z: f64,
    pub travel: Point,
    pub bottom: f64,
    pub half_width: f64,
    pub height: f64,
}
impl Envelope {
    /// Offset, width and height of each panel, including the exit tab.
    pub fn panels(mut self, panels: &[(f64, f64, f64)]) -> Option<Self> {
        let &(offset, width, height) = panels.first()?;
        self.half_width = offset.abs() + width / 2.;
        self.height = height;
        for &(offset, width, height) in &panels[1..] {
            let edge = offset.abs() + width / 2.;
            if edge > self.half_width {
                self.half_width = edge;
            }
            if height > self.height {
                self.height = height;
            }
        }
        Some(self)
    }
    pub fn overlaps(&self, other: &Self, clearance: f64) -> bool {
        if self.bottom > other.bottom + other.height + 0.8
            || other.bottom > self.bottom + self.height + 0.8
        {
            return false;
        }
        let (a, b) = (self.travel, other.travel);
        let (ra, rb) = (right(a), right(b));
        let d = delta(self.centre, other.centre);
        // Separating axes of both boards matter on bends. Exact contact counts.
        for axis in [a, b, ra, rb] {
            let reach = self.half_width * dot(ra, axis).abs()
                + other.half_width * dot(rb, axis).abs()
                + 0.25 * (dot(a, axis).abs() + dot(b, axis).abs())
                + clearance;
            if dot(d, axis).abs() > reach {
                return false;
            }
        }
        true
    }
    fn nearby(&self, other: &Self) -> bool {
        let d = delta(self.centre, other.centre);
        let dz = self.z - other.z;
        (dot(d, d) + dz * dz).sqrt() < 25. && dot(self.travel, other.travel) > 0.98
    }
    /// For compatible assemblies, indicate whether the existing distance text wins.
    pub fn merge(
        &self,
        other: &Self,
        same_distance: bool,
        exit: bool,
        other_exit: bool,
    ) -> Option<bool> {
        let aligned = dot(self.travel, other.travel) > 0.98
            && dot(delta(self.centre, other.centre), right(other.travel)).abs() < 3.;
        (aligned && (same_distance || !exit || !other_exit)).then_some(other_exit)
    }
    pub fn retries(&self) -> [Point; 8] {
        std::array::from_fn(|i| {
            let shift = 8. * (i + 1) as f64;
            [
                self.centre[0] - self.travel[0] * shift,
                self.centre[1] - self.travel[1] * shift,
            ]
        })
    }
}

#[derive(Default)]
pub struct Layout {
    placed: Vec<(usize, Envelope)>,
}

#[derive(Debug, PartialEq)]
pub enum Decision {
    Duplicate,
    Clear,
    Conflict(usize),
}

impl Layout {
    /// A later duplicate outranks an earlier collision. Preserve the first
    /// conflicting index while scanning the remaining signatures.
    pub fn inspect(&self, key: usize, sign: &Envelope) -> Decision {
        let mut decision = Decision::Clear;
        for (i, (id, other)) in self.placed.iter().enumerate() {
            if *id == key && sign.nearby(other) {
                return Decision::Duplicate;
            }
            if decision == Decision::Clear && sign.overlaps(other, 0.5) {
                decision = Decision::Conflict(i);
            }
        }
        decision
    }
    pub fn blocked(&self, sign: &Envelope, skip: Option<usize>) -> bool {
        self.placed
            .iter()
            .enumerate()
            .any(|(i, (_, other))| Some(i) != skip && sign.overlaps(other, 0.5))
    }
    pub fn accept(&mut self, key: usize, sign: Envelope, replace: Option<usize>) -> bool {
        if let Some(i) = replace {
            if i >= self.placed.len() {
                return false;
            }
            self.placed.remove(i);
        }
        self.placed.push((key, sign));
        true
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn board(x: f64, y: f64) -> Envelope {
        Envelope {
            centre: [x, y],
            travel: [1., 0.],
            z: 0.,
            bottom: 6.,
            half_width: 3.,
            height: 4.,
        }
    }
    #[test]
    fn duplicates_constrain_later_members() {
        let approach = |x, label| Approach {
            end: [x, 0.],
            travel: [1., 0.],
            before: [x - 50., 0.],
            label,
        };
        assert_eq!(
            groups(&[approach(0., 1), approach(-20., 1), approach(10., 2)]),
            [vec![0], vec![2]]
        );
        assert_eq!(
            groups(&[approach(0., 1), approach(25., 1)]),
            [vec![0], vec![1]]
        );
    }
    #[test]
    fn contact_and_panel_extents() {
        let a = board(0., 0.);
        assert!(a.overlaps(&board(1., 6.5), 0.5));
        assert!(!a.overlaps(&board(1.001, 0.), 0.5));
        let b = board(0., 8.);
        assert!(!a.overlaps(&b, 0.5));
        assert!(a
            .panels(&[(-5., 2., 5.), (0., 4., 1.)])
            .unwrap()
            .overlaps(&b, 0.5));
        assert!(!a.overlaps(&Envelope { bottom: 10.81, ..a }, 0.5));
        assert!(a.panels(&[]).is_none());
    }
    #[test]
    fn later_duplicate_beats_first_conflict() {
        let mut layout = Layout::default();
        let a = board(0., 0.);
        layout.accept(0, a, None);
        layout.accept(1, board(8., 0.), None);
        assert_eq!(layout.inspect(1, &a), Decision::Duplicate);
        assert_eq!(layout.inspect(2, &a), Decision::Conflict(0));
        assert_eq!(
            layout.inspect(0, &Envelope { z: 25., ..a }),
            Decision::Conflict(0)
        );
        assert!(!layout.blocked(&a, Some(0)));
        assert!(!layout.accept(3, a, Some(99)));
        assert!(layout.accept(3, a, Some(0)));
        assert_eq!(layout.inspect(0, &a), Decision::Conflict(1));
    }
    #[test]
    fn branch_merge_distance_and_alignment() {
        let a = board(0., 0.);
        assert_eq!(a.merge(&a, false, true, true), None);
        assert_eq!(a.merge(&a, false, false, true), Some(true));
        assert_eq!(a.merge(&a, true, true, false), Some(false));
        assert_eq!(a.merge(&board(0., 3.), true, true, true), None);
        assert_eq!(
            a.merge(
                &Envelope {
                    travel: [0.98, 0.],
                    ..a
                },
                true,
                true,
                true
            ),
            None
        );
    }
    #[test]
    fn retries_and_half_open_ownership() {
        let a = board(64., 10.);
        assert_eq!(a.retries()[0], [56., 10.]);
        assert_eq!(a.retries()[7], [0., 10.]);
        let tile = [0., 0., 64., 64.];
        assert!(owns(tile, a.retries()[7]));
        assert!(!owns(tile, a.centre));
    }
}
