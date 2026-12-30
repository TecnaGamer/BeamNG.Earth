//! Move the game-visible tiles, camera and vehicle into a new ENU frame.
//! Preserve the original ECEF operation order. Composing a single affine
//! transform changes low bits at coverage and teleport boundaries.
pub use crate::geodesy::Frame;

pub type Position = (f64, f64);
pub type Bounds = (f64, f64, f64, f64);

pub struct Shift {
    pub from: Frame,
    pub to: Frame,
}

pub struct Location {
    pub projected: Position,
    pub focus: Position,
    pub camera: Option<Position>,
    pub teleport: bool,
}

impl Shift {
    pub fn project(&self, (e, n): Position) -> Position {
        let s = &self.from;
        let d = &self.to;
        let (x, y, z) = crate::geodesy::to_ecef(e, n, 0., &s.origin, &s.rotation);
        let (east, north, _) = crate::geodesy::to_enu(x, y, z, &d.origin, &d.rotation);
        (east, north)
    }

    pub fn bounds(&self, (x0, y0, x1, y1): Bounds) -> Bounds {
        let (e, n) = self.project((x0, y0));
        let mut b = (e, n, e, n);
        // NumPy's reduction keeps the last of two equal values including
        // the sign of zero. A NaN anywhere invalidates that axis.
        for xy in [
            (x1, y0),
            (x0, y1),
            (x1, y1),
            ((x0 + x1) / 2., (y0 + y1) / 2.),
        ] {
            let (x, y) = self.project(xy);
            if x <= b.0 || x.is_nan() {
                b.0 = x;
            }
            if y <= b.1 || y.is_nan() {
                b.1 = y;
            }
            if x >= b.2 || x.is_nan() {
                b.2 = x;
            }
            if y >= b.3 || y.is_nan() {
                b.3 = y;
            }
        }
        b
    }

    pub fn location(
        &self,
        focus: Position,
        view: Option<Position>,
        first: Option<(Position, Bounds)>,
    ) -> Location {
        let projected = self.project(focus);
        let (x, y) = projected;
        if let Some((center, (left, bottom, right, top))) = first {
            if !(left <= x && x <= right && bottom <= y && y <= top) {
                return Location {
                    projected,
                    focus: center,
                    camera: None,
                    teleport: true,
                };
            }
        }
        Location {
            projected,
            focus: projected,
            camera: view.map(|xy| self.project(xy)),
            teleport: false,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn axes() -> Frame {
        Frame {
            origin: [0.; 3],
            rotation: [[1., 0., 0.], [0., 1., 0.], [0., 0., 1.]],
        }
    }
    #[test]
    fn rotated_tile() {
        let mut to = axes();
        to.origin = [10., -12., 2.];
        to.rotation = [[0., -1., 0.], [1., 0., 0.], [0., 0., 1.]];
        let shift = Shift { from: axes(), to };
        assert_eq!(shift.bounds((2., 3., 12., 23.)), (-35., -8., -15., 2.));
    }
    #[test]
    fn block_edges_are_inside() {
        let shift = Shift {
            from: axes(),
            to: axes(),
        };
        let first = Some(((0., 0.), (-512., -512., 512., 512.)));
        let view = Some((15., 20.));
        let p = shift.location((512., -512.), view, first);
        assert_eq!(p.camera, view);
        assert!(!p.teleport);
        let p = shift.location((512f64.next_up(), -512.), view, first);
        assert_eq!(p.camera, None);
        assert_eq!(p.focus, (0., 0.));
        assert!(p.teleport);
    }
}
