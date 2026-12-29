//! Spatial exclusion for route markers supplied by the weekly junction index.
use crate::{dm::Dm, py_hypot};
use std::collections::HashMap;
pub type Point = [f64; 2];
pub type Bounds = (f64, f64, f64, f64);
pub type Panel = (String, String, String, String);
const METRES: f64 = 111320.;
pub const SEPARATION: f64 = 2400.;
pub struct Site<K = Panel> {
    pub id: i64,
    pub point: Point,
    pub routes: Vec<K>,
}
pub fn distance(a: Point, b: Point) -> f64 {
    let scale = ((a[1] + b[1]) / 2.).to_radians().dcos();
    METRES * py_hypot((a[0] - b[0]) * scale, a[1] - b[1])
}

// Bucket width in each axis is at least the exclusion radius, even at
// the largest absolute latitude in the batch. At a pole use one column.
// A bucket is only a broad phase. Exact key and distance checks decide.
pub fn select<K: PartialEq>(
    sites: &[&Site<K>],
    bounds: Option<Bounds>,
    existing: Option<&[Site<K>]>,
) -> Vec<usize> {
    let rivals: Vec<_> = match existing {
        Some(others) => others.iter().collect(),
        None => sites.to_vec(),
    };
    let max_lat = sites
        .iter()
        .chain(&rivals)
        .map(|s| s.point[1].abs())
        .fold(0., f64::max);
    let dy = METRES / (2. * SEPARATION);
    let dx = if max_lat >= 90. {
        0.
    } else {
        dy * max_lat.to_radians().dcos()
    };
    let cell = |[x, y]: Point| ((x * dx).floor() as i32, (y * dy).floor() as i32);
    let mut grid = HashMap::<_, Vec<&Site<K>>>::new();
    // Include lower-priority losers: local minima, not greedy placement.
    for other in rivals {
        if !other.routes.is_empty() {
            grid.entry(cell(other.point)).or_default().push(other);
        }
    }
    let mut result = Vec::new();
    'candidate: for (i, &s) in sites.iter().enumerate() {
        let [lon, lat] = s.point;
        if let Some((x0, y0, x1, y1)) = bounds {
            if !(x0 <= lon && lon < x1 && y0 <= lat && lat < y1) {
                continue;
            }
        }
        let (x, y) = cell(s.point);
        for ix in x.saturating_sub(1)..=x.saturating_add(1) {
            for iy in y.saturating_sub(1)..=y.saturating_add(1) {
                let Some(neighbours) = grid.get(&(ix, iy)) else {
                    continue;
                };
                if neighbours.iter().any(|o| {
                    (existing.is_some() || o.id < s.id)
                        && s.routes.iter().any(|r| o.routes.contains(r))
                        && distance(s.point, o.point) < SEPARATION
                }) {
                    continue 'candidate;
                }
            }
        }
        result.push(i);
    }
    result
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::dm::interp1;
    use blake2::{digest::consts::U7, Blake2b, Digest};
    type Panel = (String, String, String);
    const STEP: f64 = 700.;
    // Historical fixture for the draft's station-ID test only.
    type Site = super::Site<Panel>;
    pub struct Way {
        pub id: i64,
        pub points: Vec<Point>,
        pub one: i8,
        pub posted: (String, String),
        // The OSM reader supplies unique route references in the index's order.
        pub routes: Vec<(String, String, bool)>,
    }
    pub struct Post {
        pub site: Site,
        pub way: i64,
        pub axis: Point,
        pub approach: Vec<Point>,
    }

    fn id(way: i64, station: usize, direction: i8) -> i64 {
        // Same tuple representation and little-endian, seven-byte digest as
        // routeindex.uid, including the spaces after each comma.
        let key = format!("('fallback-shield-v1', {way}, {station}, {direction})");
        let mut bytes = [0; 8];
        bytes[..7].copy_from_slice(&Blake2b::<U7>::digest(key.as_bytes()));
        -(1i64 << 60) - i64::from_le_bytes(bytes)
    }

    fn delta(a: Point, b: Point, scale: f64) -> Point {
        [(b[0] - a[0]) * scale, (b[1] - a[1]) * METRES]
    }
    fn norm([x, y]: Point) -> f64 {
        (x * x + y * y).sqrt()
    }

    fn panels(way: &Way, direction: i8, axis: Point) -> Vec<Panel> {
        let posted = if direction > 0 {
            &way.posted.0
        } else {
            &way.posted.1
        };
        way.routes
            .iter()
            .take(3)
            .map(|(route, number, odd)| {
                let kind = if route == "I" { "interstate" } else { "us" };
                let facing = if !posted.is_empty() {
                    posted.as_str()
                } else if *odd {
                    if axis[1] >= 0. {
                        "NORTH"
                    } else {
                        "SOUTH"
                    }
                } else if axis[0] >= 0. {
                    "EAST"
                } else {
                    "WEST"
                };
                (kind.into(), number.clone(), facing.into())
            })
            .collect()
    }

    fn stations(way: &Way, out: &mut Vec<Post>) -> Result<(), &'static str> {
        let path = &way.points;
        if path.len() < 2 {
            return Ok(());
        }
        let scale = METRES * path[0][1].to_radians().dcos();
        let mut arc = Vec::with_capacity(path.len());
        let mut length = 0.;
        arc.push(0.);
        for pair in path.windows(2) {
            length += norm(delta(pair[0], pair[1], scale));
            arc.push(length);
        }
        if length < 10. {
            return Ok(());
        }
        if !length.is_finite() {
            return Err("non-finite route length");
        }
        let n = (length / STEP).ceil() as usize;
        let directions: &[i8] = match way.one {
            1 => &[1],
            -1 => &[-1],
            _ => &[1, -1],
        };
        out.try_reserve(n.saturating_mul(directions.len()))
            .map_err(|_| "too many route stations")?;
        let x: Vec<_> = path.iter().map(|p| p[0]).collect();
        let y: Vec<_> = path.iter().map(|p| p[1]).collect();
        let at = |s| [interp1(s, &arc, &x), interp1(s, &arc, &y)];
        let step = length / n as f64;
        for k in 0..n {
            // linspace pins its final element, even if step*n rounds away.
            let end = if k + 1 == n {
                length
            } else {
                (k + 1) as f64 * step
            };
            let station = (k as f64 * step + end) / 2.;
            let point = at(station);
            let a = (station - 60.).max(0.);
            let b = (station + 60.).min(length);
            let lo = arc.partition_point(|&s| s <= a);
            let hi = arc.partition_point(|&s| s < b);
            let start = at(a);
            let finish = at(b);
            for &direction in directions {
                let mut approach = Vec::with_capacity(hi.saturating_sub(lo) + 2);
                approach.push(start);
                if lo < hi {
                    approach.extend_from_slice(&path[lo..hi]);
                }
                approach.push(finish);
                if direction < 0 {
                    approach.reverse();
                }
                let mut axis = delta(approach[0], *approach.last().unwrap(), scale);
                let div = norm(axis).max(1e-9);
                axis[0] /= div;
                axis[1] /= div;
                out.push(Post {
                    site: Site {
                        id: id(way.id, k, direction),
                        point,
                        routes: panels(way, direction, axis),
                    },
                    way: way.id,
                    axis,
                    approach,
                });
            }
        }
        Ok(())
    }

    pub fn posts(mut ways: Vec<Way>, bounds: Option<Bounds>) -> Result<Vec<Post>, &'static str> {
        ways.sort_by_key(|w| w.id);
        let mut posts = Vec::new();
        for way in ways {
            stations(&way, &mut posts)?;
        }
        if bounds.is_some() {
            let chosen = select(
                &posts.iter().map(|p| &p.site).collect::<Vec<_>>(),
                bounds,
                None,
            );
            let mut keep = chosen.into_iter().peekable();
            let mut i = 0;
            posts.retain(|_| {
                let selected = keep.next_if_eq(&i).is_some();
                i += 1;
                selected
            });
        }
        Ok(posts)
    }

    #[test]
    fn full_way_ids_and_reverse_approach() {
        let way = Way {
            id: 17,
            points: vec![[1., 34.], [1., 34.005]],
            one: 0,
            posted: (String::new(), String::new()),
            routes: vec![("US".into(), "4".into(), false)],
        };
        let result = posts(vec![way], None).unwrap();
        assert_eq!(result.len(), 2);
        assert_eq!(result[0].site.id, -1221431729896570131);
        assert_eq!(result[1].site.id, -1162301283874332683);
        assert_eq!(result[0].axis, [0., 1.]);
        assert_eq!(result[1].axis, [0., -1.]);
        assert_eq!(result[0].approach[0], result[1].approach[1]);
    }
    #[test]
    fn halo_rivals_and_discarded_candidates_still_count() {
        let sites: Vec<_> = [0., 0.015, 0.030, 0.060]
            .into_iter()
            .enumerate()
            .map(|(id, y)| Site {
                id: id as i64,
                point: [0., y],
                routes: vec![("us".into(), "5".into(), "NORTH".into())],
            })
            .collect();
        let refs: Vec<_> = sites.iter().collect();
        assert_eq!(select(&refs, Some((-1., 0.01, 1., 0.061)), None), vec![3]);
        assert!(select(&refs, None, Some(&sites)).is_empty());
    }
}
