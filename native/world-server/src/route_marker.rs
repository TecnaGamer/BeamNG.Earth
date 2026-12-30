//! Standalone route shields. Projected road data and sampled elevations
//! enter as values, with no dependency on a map, texture store or worker.
pub type XY = [f64; 2];
pub type Point = [f64; 3];
pub type Panel = (f64, f64, f64);
pub type Face = [usize; 3];
pub type Art = ([Point; 3], [(f64, f64); 3]);
pub type Border = ([Point; 4], i64);

pub struct Template {
    pub artwork: bool,
    pub aspect: f64,
    pub direction: bool,
    pub plaque: bool,
}
pub struct Layout {
    pub panels: Vec<Panel>,
    pub total: f64,
    pub width: f64,
    pub height: f64,
}
pub fn layout(rows: &[Template]) -> Option<Layout> {
    let mut panels = Vec::with_capacity(rows.len());
    let (mut total, mut error, mut top) = (0.0_f64, 0., 0.0_f64);
    for row in rows {
        let (w, h) = if row.artwork {
            if row.aspect == 0. {
                return None;
            }
            (row.aspect.max(1.), (1. / row.aspect).max(1.))
        } else {
            (1., 1.13)
        };
        // Compensate the sum like CPython 3.12, but advance the cursor
        // sequentially so neighbouring panels retain their exact positions.
        let sum = total + w;
        error += if total >= w {
            (total - sum) + w
        } else {
            (w - sum) + total
        };
        total = sum;
        let base = direction_base(h);
        top = top.max(h);
        if row.direction {
            top = top.max(base + 0.36);
        }
        if row.plaque {
            top = top.max(base + 0.70);
        }
        panels.push((0., w, h));
    }
    total = (total + error) + 0.15 * rows.len().saturating_sub(1) as f64;
    let mut cursor = -total / 2.;
    for (y, w, _) in &mut panels {
        *y = cursor + *w / 2.;
        cursor += *w + 0.15;
    }
    Some(Layout {
        panels,
        total,
        width: total.max(1.05),
        height: top + 0.04,
    })
}
fn direction_base(height: f64) -> f64 {
    1.18_f64.max(height + 0.05)
}
fn dot(a: XY, b: XY) -> f64 {
    a[0] * b[0] + a[1] * b[1]
}
fn shift(p: XY, dir: XY, d: f64) -> XY {
    [p[0] + dir[0] * d, p[1] + dir[1] * d]
}
pub fn in_query([x, y]: XY, [x0, y0, x1, y1]: [f64; 4], margin: f64) -> bool {
    x0 - margin <= x && x < x1 + margin && y0 - margin <= y && y < y1 + margin
}
pub fn sidewalk(line: &[(XY, XY)], side: f64, width: f64, walk: f64) -> Vec<XY> {
    let mut poly = Vec::with_capacity(2 * line.len() + 1);
    for &(p, c) in line {
        poly.push(std::array::from_fn(|k| p[k] + c[k] * side * width / 2.));
    }
    for &(p, c) in line.iter().rev() {
        poly.push(shift(p, c.map(|v| v * side), width / 2. + walk + 1.));
    }
    if let Some(&p) = poly.first() {
        poly.push(p);
    }
    poly
}
pub struct Road {
    pub distance: f64,
    pub id: String,
    pub tangent: XY,
    pub one_way: Option<f64>,
}
pub fn choose(direction: XY, rows: &[Road], left: bool) -> Option<(usize, XY, XY)> {
    let mut best: Option<(usize, XY, XY)> = None;
    for (i, row) in rows.iter().enumerate() {
        if row.distance > 30. {
            continue;
        }
        let travel = match row.one_way {
            Some(sign) => row.tangent.map(|x| x * sign),
            None if dot(row.tangent, direction) >= 0. => row.tangent,
            None => row.tangent.map(|x| -x),
        };
        if dot(travel, direction) >= 0.8 {
            if let Some((j, _, _)) = best {
                let prev = &rows[j];
                if (row.distance, &row.id) >= (prev.distance, &prev.id) {
                    continue;
                }
            }
            let mut right = [travel[1], -travel[0]];
            if left {
                right = right.map(|x| -x);
            }
            best = Some((i, travel, right));
        }
    }
    best
}
pub fn crossing(distance: f64, tangent: XY, travel: XY) -> bool {
    distance < 30. && dot(tangent, travel).abs() < 0.85
}
pub struct Sites {
    pub points: Vec<XY>,
    pub clearances: [f64; 3],
}
pub fn sites(
    at: XY,
    right: XY,
    cross: [XY; 2],
    t: f64,
    road: f64,
    width: f64,
    mapped: Option<XY>,
) -> Sites {
    let half = width / 2.;
    let points = if let Some(point) = mapped {
        vec![point]
    } else {
        let c = std::array::from_fn(|k| cross[0][k] * (1. - t) + cross[1][k] * t);
        let edge = dot(c, right).abs() * road / 2.;
        let start = edge + half + 3.;
        let stop = edge + half + 13.;
        // Preserve arange's floating endpoint count and computed stride.
        let step = (start + 1.) - start;
        (0..(stop - start).ceil() as usize)
            .map(|i| shift(at, right, start + i as f64 * step))
            .collect()
    };
    Sites {
        points,
        clearances: [half + 0.35, half + 1., half + 0.5],
    }
}
pub fn samples(centre: XY, right: XY, road: XY, width: f64, posts: &[f64]) -> Vec<XY> {
    let mut points = Vec::with_capacity(posts.len() + 4);
    points.push(centre);
    points.extend(posts.iter().map(|&off| shift(centre, right, off)));
    points.push(road);
    points.push(shift(centre, right, -width / 2.));
    points.push(shift(centre, right, width / 2.));
    points
}
pub fn heights(width: f64, values: &[f64]) -> Option<(f64, Vec<f64>)> {
    let (&z, other) = values.split_first()?;
    let (posts, tail) = other.split_at(other.len().checked_sub(3)?);
    let (road, a, b) = (tail[0] - z, tail[1] - z, tail[2] - z);
    let bases: Vec<_> = posts.iter().map(|h| h - z).collect();
    if ![z, road, a, b].iter().chain(&bases).all(|x| x.is_finite()) || (b - a).abs() > width * 0.6 {
        return None;
    }
    let high = bases.iter().copied().fold(a.max(b), f64::max);
    Some(((1.75 + high).max(road + 1.6), bases))
}

pub fn supports(posts: &[f64], bases: &[f64], bottom: f64, height: f64) -> Vec<(Point, Point)> {
    posts
        .iter()
        .zip(bases)
        .map(|(&y, &z)| {
            (
                [-0.13, y - 0.032, z - 0.15],
                [-0.045, y + 0.032, bottom + height - 0.08],
            )
        })
        .collect()
}
pub fn plaques(bottom: f64, height: f64) -> [f64; 4] {
    let base = bottom + direction_base(height);
    [base + 0.40, base + 0.46, base, base + 0.07]
}
/// The caller supplies either the normalized outline of a state or a
/// prepositioned rounded rectangle. UVs come from the transformed points.
pub fn art(
    ring: &[XY],
    profile: Option<&[Face]>,
    y: f64,
    b: f64,
    w: f64,
    h: f64,
) -> Option<Vec<Art>> {
    let vertex = |i: usize| {
        ring.get(i).map(|&[x, z]| {
            if profile.is_some() {
                [x * w + y, z * h + b]
            } else {
                [x, z]
            }
        })
    };
    let mut out = Vec::new();
    let mut emit = |[i, j, k]: Face| {
        let p = [vertex(i)?, vertex(j)?, vertex(k)?];
        out.push((
            p.map(|[x, z]| [0.067, x, z]),
            p.map(|[x, z]| ((x - y) / w + 0.5, (z - b) / h)),
        ));
        Some(())
    };
    if let Some(faces) = profile {
        for &f in faces {
            emit(f)?;
        }
    } else {
        for i in 2..ring.len() {
            emit([0, i - 1, i])?;
        }
    }
    Some(out)
}

/// Only visit triangles emitted by this shield. Each backing vertex is
/// translated through world coordinates before returning to tile space.
pub fn backing(
    start: usize,
    points: &[Point],
    faces: &[Face],
    origin: Point,
    face: Point,
) -> Vec<Point> {
    let mut out = Vec::with_capacity(3 * faces.len());
    let shift = face.map(|v| -0.12 * v);
    for tri in faces {
        if tri.iter().all(|&i| i >= start && i - start < points.len()) {
            for &i in tri.iter().rev() {
                let p = points[i - start];
                out.push(std::array::from_fn(|k| {
                    p[k] + origin[k] + shift[k] - origin[k]
                }));
            }
        }
    }
    out
}

pub fn borders(rings: &[Vec<XY>; 3], border: i64, fill: i64) -> (Vec<Border>, Vec<[Point; 3]>) {
    let at = |[x, z]: XY| [0.05, x, z];
    let mut quads = Vec::new();
    for (pair, colour) in rings.windows(2).zip([fill, border]) {
        let (outer, inner) = (&pair[0], &pair[1]);
        for i in 0..outer.len().min(inner.len()) {
            quads.push((
                [
                    outer[i],
                    outer[(i + 1) % outer.len()],
                    inner[(i + 1) % inner.len()],
                    inner[i],
                ]
                .map(at),
                colour,
            ));
        }
    }
    let inner = &rings[2];
    let fan = (2..inner.len())
        .map(|i| [inner[0], inner[i - 1], inner[i]].map(at))
        .collect();
    (quads, fan)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn layout_keeps_gutters_and_plaques() {
        let row = |aspect| Template {
            artwork: true,
            aspect,
            direction: true,
            plaque: true,
        };
        let l = layout(&[row(0.5), row(2.)]).unwrap();
        assert_eq!(l.total, 3.15);
        assert_eq!(l.height, 2.05 + 0.70 + 0.04);
        assert_eq!(l.panels[0].0, -3.15 / 2. + 0.5);
        assert_eq!(layout(&[]).unwrap().width, 1.05);
        assert!(layout(&[row(0.)]).is_none());
    }
    #[test]
    fn ties_and_thresholds() {
        let road = |id: &str| Road {
            distance: 30.,
            id: id.into(),
            one_way: None,
            tangent: [-0.8, -0.6],
        };
        assert_eq!(
            choose([1., 0.], &[road("b"), road("a"), road("a")], true),
            Some((1, [0.8, 0.6], [-0.6, 0.8]))
        );
        assert!(!crossing(30., [0., 1.], [1., 0.]));
        assert!(!crossing(29., [0.85, 0.], [1., 0.]));
        assert!(crossing(29., [0., 1.], [1., 0.]));
    }
    #[test]
    fn offsets_and_slope() {
        let s = sites([0., 0.], [0., -1.], [[0., 1.]; 2], 0.5, 12., 2., None);
        assert_eq!(s.points.len(), 10);
        assert_eq!(s.points[0], [0., -10.]);
        assert_eq!(heights(2., &[0., 1., 3., 0., 1.2]), Some((4.6, vec![1.])));
        assert_eq!(heights(2., &[0., 0., 0., 1.201]), None);
        assert_eq!(heights(2., &[0., 0., 0., f64::NAN]), None);
    }
    #[test]
    fn local_backing_reverses_winding() {
        let points = [[1., 0., 3.], [2., 0., 1.], [4., 0., 0.]];
        let b = backing(
            3,
            &points,
            &[[2, 3, 4], [3, 4, 5], [4, 5, 6]],
            [0.; 3],
            [0., 1., 0.],
        );
        assert_eq!(b, [[4., -0.12, 0.], [2., -0.12, 1.], [1., -0.12, 3.]]);
    }
    #[test]
    fn profile_and_rectangle_uvs() {
        let r = [[-0.5, 0.], [0.5, 0.], [0.5, 1.]];
        let v = art(&r, Some(&[[0, 1, 2]]), 2., 3., 4., 5.).unwrap();
        assert_eq!(v[0].1, [(0., 0.), (1., 0.), (1., 1.)]);
        assert_eq!(art(&r, None, 0., 0., 1., 1.).unwrap().len(), 1);
        assert!(art(&r, Some(&[[0, 1, 9]]), 0., 0., 1., 1.).is_none());
    }
}
