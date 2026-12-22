//! Convert building rings into ordered wall segments in a cell's local
//! frame. The source already includes a closing vertex when appropriate.
use super::levels::Ring;
use crate::geodesy::{g2e_one, Frame};

fn segments<T: Copy>(frame: &Frame, rings: &[Ring<'_>], convert: impl Fn(f64) -> T) -> Vec<[T; 4]> {
    let valid = rings.iter().copied().filter(|ring| ring.len() >= 3);
    let count = valid.clone().map(|ring| ring.len() - 1).sum();
    let mut output = Vec::with_capacity(count);
    let project = |[lon, lat]: [f64; 2]| {
        let (x, y, _) = g2e_one(lat, lon, 0., &frame.origin, &frame.rotation);
        [convert(x), convert(y)]
    };
    for ring in valid {
        let first = project(ring[0]);
        let key = ring[0].map(f64::to_bits);
        let mut previous = first;
        for &p in &ring[1..] {
            // Most outlines end at the first vertex. Reuse its transform
            // only on exact agreement, including the signs of zeros.
            let next = if p.map(f64::to_bits) == key {
                first
            } else {
                project(p)
            };
            output.push([previous[0], previous[1], next[0], next[1]]);
            previous = next;
        }
    }
    output
}

/// Stored wall coordinates, rounded once directly into the final buffer.
pub fn polygon_walls(frame: &Frame, rings: &[Ring<'_>]) -> Vec<[f32; 4]> {
    segments(frame, rings, |x| x as f32)
}

/// Original local metres before conversion to the shared wall file format.
pub fn polygon_walls_f64(frame: &Frame, rings: &[Ring<'_>]) -> Vec<[f64; 4]> {
    segments(frame, rings, |x| x)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn short_rings_and_gaps_create_no_walls() {
        let frame = Frame::new(0., 0., 0.);
        let a = [[0., 0.], [0.001, 0.], [0.001, 0.001]];
        let b = [[1., 1.], [1., 1.], [1.001, 1.]];
        let walls = polygon_walls(&frame, &[&[], &a[..2], &a, &a[..1], &b]);
        assert_eq!(walls.len(), 4);
        assert_eq!(walls[0][..2], [0., 0.]);
        assert_eq!(walls[0][2..], walls[1][..2]);
        assert_ne!(walls[1][2..], walls[2][..2]);
        assert_eq!(walls[2][..2], walls[2][2..]);
        assert!(polygon_walls(&frame, &[&[], &a[..2]]).is_empty());
    }

    #[test]
    fn closure_and_wall_store_rounding() {
        let frame = Frame::new(63.4, 179.999, 3.);
        let a = [
            [179.9999, 63.4001],
            [-179.9999, 63.4001],
            [-179.9999, 63.4002],
            [179.9999, 63.4001],
        ];
        let exact = polygon_walls_f64(&frame, &[&a]);
        let stored = polygon_walls(&frame, &[&a]);
        assert_eq!(exact.len(), 3);
        assert_eq!(exact[2][2..], exact[0][..2]);
        assert!(exact.iter().flatten().all(|v| v.abs() < 100.));
        for (i, segment) in exact.iter().enumerate() {
            assert_eq!(stored[i], segment.map(|x| x as f32));
        }
    }
}
