//! Point ownership in a tile's own tangent plane. Its edges are curved
//! and its meridians converge, so a bounding rectangle alone is insufficient.
use crate::geotiles::{bounds, quad, tile_of, Frame};

pub struct TileOwnership {
    frame: Frame,
    zoom: u32,
    key: (i64, i64),
    corners: [[f64; 2]; 4],
    outer: [f64; 4],
    inner: [f64; 4],
    limit: [f64; 4],
}

impl TileOwnership {
    pub fn new(origin: (f64, f64), zoom: u32, key: (i64, i64), edge: f64) -> Option<Self> {
        if zoom >= 64 {
            return None;
        }
        let frame = Frame::new(origin.0, origin.1);
        let (x, y) = key;
        let q = quad(&frame, zoom, x, y);
        let (s, w, n, e) = bounds(zoom, x, y);
        let lon = 0.5 * (w + e);
        let lat = 0.5 * (s + n);
        // The midpoints of the parallels can bow past the corner bounds.
        let mid = [(s, lon), (n, lon), (lat, w), (lat, e)].map(|(la, lo)| {
            let [u, v, _] = frame.geodetic_to_world(la, lo, 0.);
            [u, v]
        });
        let mut outer = [q[0][0], q[0][1], q[0][0], q[0][1]];
        for &[u, v] in q.iter().chain(&mid) {
            // As in a column reduction, keep the later value on a tie.
            if u <= outer[0] {
                outer[0] = u;
            }
            if v <= outer[1] {
                outer[1] = v;
            }
            if u >= outer[2] {
                outer[2] = u;
            }
            if v >= outer[3] {
                outer[3] = v;
            }
        }
        let inner = [
            q[0][0].max(q[3][0]).max(mid[2][0]) + edge,
            q[0][1].max(q[1][1]).max(mid[0][1]) + edge,
            q[1][0].min(q[2][0]).min(mid[3][0]) - edge,
            q[2][1].min(q[3][1]).min(mid[1][1]) - edge,
        ];
        let limit = [
            outer[0] - edge,
            outer[1] - edge,
            outer[2] + edge,
            outer[3] + edge,
        ];
        Some(Self {
            frame,
            zoom,
            key,
            corners: q,
            outer,
            inner,
            limit,
        })
    }

    pub fn corners(&self) -> [[f64; 2]; 4] {
        self.corners
    }
    pub fn bounds(&self) -> [f64; 4] {
        self.outer
    }
    pub fn inner(&self) -> [f64; 4] {
        self.inner
    }

    #[inline]
    pub fn owns(&self, x: f64, y: f64) -> bool {
        let [w, s, e, n] = self.inner;
        if x >= w && x <= e && y >= s && y <= n {
            return true;
        }
        let [w, s, e, n] = self.limit;
        if x < w || x > e || y < s || y > n {
            return false;
        }
        // Same three corrections as world_to_geodetic, without solving
        // for a height. A NaN still takes this path unless excluded above.
        let (lat, lon) = self.frame.world_to_latlon(x, y);
        tile_of(lat, lon, self.zoom) == self.key
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::geotiles::centre;
    fn tile(z: u32, key: (i64, i64)) -> TileOwnership {
        TileOwnership::new(centre(z, key.0, key.1), z, key, 0.003).unwrap()
    }
    #[test]
    fn interior_and_exclusion() {
        let t = tile(17, (37643, 49960));
        let [w, s, e, n] = t.inner();
        assert!(t.owns(w, s) && t.owns(e, n) && t.owns(0., 0.));
        assert!(!t.owns(f64::INFINITY, 0.));
        assert!(!t.owns(0., f64::NEG_INFINITY));
        assert!(TileOwnership::new((0., 0.), 64, (0, 0), 0.003).is_none());
    }
    #[test]
    fn corners_and_parallel_bows_use_exact_tile_ids() {
        for key in [(0, 1), (37643, 49960), (72000, 95500), (131071, 131070)] {
            let t = tile(17, key);
            let [w, s, e, n] = t.bounds();
            for [x, y] in t.corners() {
                assert!(w <= x && x <= e && s <= y && y <= n);
                for dx in [-0.001, 0., 0.001] {
                    for dy in [-0.001, 0., 0.001] {
                        let (la, lo, _) = t.frame.world_to_geodetic(x + dx, y + dy, 0.);
                        assert_eq!(t.owns(x + dx, y + dy), tile_of(la, lo, 17) == key);
                    }
                }
            }
        }
    }
    #[test]
    fn adjacent_tiles_have_one_owner() {
        let a = tile(17, (37643, 49960));
        let b = tile(17, (37644, 49960));
        let (s, _, n, e) = bounds(17, 37643, 49960);
        for offset in [-1e-8, 1e-8] {
            let owns = |t: &TileOwnership| {
                let [x, y, _] = t.frame.geodetic_to_world((s + n) / 2., e + offset, 0.);
                t.owns(x, y)
            };
            assert_eq!((owns(&a), owns(&b)), (offset < 0., offset > 0.));
        }
    }
}
