//! Directional pairing of carriageways. A feature can have a different
//! closest partner from the one that chooses it. Resolve all winners in a
//! group before changing either road's width or direction.
use super::{
    dimensions::dual_cap,
    levels::{np_sum, Point},
    parallel,
    specs::{Feature, Ground, Pairing, Spec},
};

#[derive(Clone, Copy)]
struct Partner {
    index: usize,
    side: f64,
    gap: f64,
    width: f64,
    lanes: Option<u8>,
}

struct Line {
    index: usize,
    first: usize,
    end: usize,
    min: Point,
    max: Point,
    partner: Option<Partner>,
}

impl Line {
    fn consider(
        &mut self,
        other: &Self,
        xy: &[Point],
        ground: &[Option<Ground<'_>>],
        options: Pairing<'_>,
    ) {
        let (i, j) = (self.index, other.index);
        let a = ground[i].as_ref().unwrap().spec.road;
        let b = &ground[j].as_ref().unwrap().spec;
        if a.class == "tertiary"
            && !(a.oneway && b.road.oneway)
            && options.european_tertiary.is_some_and(|v| v[i])
        {
            return;
        }
        let street = options.street_overlap && a.urban && a.oneway && a.class == "trunk";
        let Some((side, gap)) = parallel::measure(
            &xy[self.first..self.end],
            &xy[other.first..other.end],
            street,
        ) else {
            return;
        };
        // The spatial sweep is independent of input order. Break exact
        // ties by original feature index, as in the exhaustive scan.
        if self
            .partner
            .is_none_or(|p| gap < p.gap || (gap == p.gap && j < p.index))
        {
            self.partner = Some(Partner {
                index: j,
                side,
                gap,
                width: b.width,
                lanes: b.road.lanes,
            });
        }
    }
}

fn limit(sp: &Spec<'_>, gap: f64, width: f64) -> f64 {
    let width = if sp.road.urban && sp.parking && gap <= 24. {
        (gap - 1.5).max(width).min(12.)
    } else {
        width
    };
    dual_cap(gap, width, None, None)
}

fn adjust(f: &Feature<'_>, g: &mut Ground<'_>, partner: Partner, named: bool, left_hand: bool) {
    let sp = &mut g.spec;
    let gap = partner.gap;
    if !named {
        if (sp.width + partner.width) / 2. + 0.6 > gap {
            sp.width = dual_cap(gap, sp.width, sp.road.lanes, partner.lanes);
        }
        return;
    }
    if !sp.road.oneway {
        if f.generated.count.is_some_and(|c| c > 0) {
            return;
        }
        sp.direction = if (partner.side > 0.) ^ left_hand {
            1
        } else {
            -1
        };
        sp.road.oneway = true;
        if sp.parking && !f.mapped() {
            sp.width = sp.road.carriageway(None);
        }
    }
    sp.median = Some(gap);
    if !f.mapped() {
        sp.width = limit(sp, gap, sp.width);
    }
    // Divided primaries need development on both sides, even when
    // their initial vote was urban. Use raw width, including rule NaNs.
    if sp.road.class == "primary" && gap != 0. && sp.road.urban && !g.developed_both {
        sp.road.urban = false;
        sp.width = sp.road.carriageway(f.values.raw_width());
        if !f.mapped() {
            sp.width = limit(sp, gap, sp.width);
        }
    }
}

#[derive(Default)]
struct Scratch {
    lat: Vec<f64>,
    xy: Vec<Point>,
    lines: Vec<Line>,
}

impl Scratch {
    fn group(
        &mut self,
        ids: &[(i64, &str, usize)],
        features: &[Feature<'_>],
        ground: &mut [Option<Ground<'_>>],
        options: Pairing<'_>,
    ) {
        self.lat.clear();
        self.xy.clear();
        self.lines.clear();
        for &(_, _, i) in ids {
            self.lat.extend(features[i].points.iter().map(|p| p[1]));
        }
        let Some(&origin) = ids.iter().find_map(|&(_, _, i)| features[i].points.first()) else {
            return;
        };
        let mean = np_sum(&self.lat) / self.lat.len() as f64;
        let kx = 111320. * libm::cos(mean.to_radians());
        self.xy.reserve(self.lat.len());
        let mut extent = [0f64; 2];
        for &(_, _, i) in ids {
            let points = features[i].points;
            if points.len() < 2 {
                continue;
            }
            let mut min = [f64::INFINITY; 2];
            let mut max = [f64::NEG_INFINITY; 2];
            let first = self.xy.len();
            for p in points {
                let q = [(p[0] - origin[0]) * kx, (p[1] - origin[1]) * 110540.];
                for k in 0..2 {
                    min[k] = min[k].min(q[k]);
                    max[k] = max[k].max(q[k]);
                    extent[k] = extent[k].max(q[k].abs());
                }
                self.xy.push(q);
            }
            self.lines.push(Line {
                index: i,
                first,
                end: self.xy.len(),
                min,
                max,
                partner: None,
            });
        }
        let axis = usize::from(extent[1] > extent[0]);
        let cross = 1 - axis;
        self.lines
            .sort_unstable_by(|a, b| a.min[axis].total_cmp(&b.min[axis]));
        for k in 0..self.lines.len() {
            let (first, rest) = self.lines[k..].split_first_mut().unwrap();
            for other in rest {
                // Leave a metre of slack for interpolation at the ends.
                const REACH: f64 = 46.;
                if other.min[axis] - first.max[axis] > REACH {
                    break;
                }
                if other.min[cross] - first.max[cross] > REACH
                    || first.min[cross] - other.max[cross] > REACH
                {
                    continue;
                }
                first.consider(other, &self.xy, ground, options);
                other.consider(first, &self.xy, ground, options);
            }
        }
        for l in &self.lines {
            if let Some(p) = l.partner {
                adjust(
                    &features[l.index],
                    ground[l.index].as_mut().unwrap(),
                    p,
                    ids[0].0 >= 0,
                    options.left_hand,
                );
            }
        }
    }
}

pub(super) fn apply(
    features: &[Feature<'_>],
    ground: &mut [Option<Ground<'_>>],
    options: Pairing<'_>,
) {
    let Some(names) = options.names else { return };
    let mut ids = Vec::new();
    for (i, g) in ground.iter().enumerate() {
        let Some(g) = g else { continue };
        let r = g.spec.road;
        if !matches!(
            r.class,
            "motorway" | "trunk" | "primary" | "secondary" | "tertiary"
        ) {
            continue;
        }
        if names[i] < 0 && (!r.oneway || r.link || r.class == "motorway") {
            continue;
        }
        ids.push((names[i].max(-1), r.class, i));
    }
    ids.sort_unstable();
    let mut scratch = Scratch::default();
    for group in ids.chunk_by(|a, b| a.0 == b.0 && a.1 == b.1) {
        if group.len() > 1 {
            scratch.group(group, features, ground, options);
        }
    }
}
