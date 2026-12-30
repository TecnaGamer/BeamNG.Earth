//! Mapped lane counts and short gaps on aligned highway chains. Defaults
//! and the larger multi-cell flow solve belong to later spec stages.
#[path = "../../../../earthfast/src/roadlanes/chains.rs"]
mod chains;

use super::widths::{self, Lanes, Rule};

pub struct Way<'a> {
    pub class: &'a str,
    pub subclass: &'a str,
    pub junction: &'a str,
    /// Only a single part with one ring can contribute highway ends.
    pub line: Option<&'a [[f64; 2]]>,
    /// None for a missing layer column. Some(NaN) for a missing cell in
    /// that column, which suppresses the fallback to osm_lanes.
    pub lane_count: Option<f64>,
    pub osm_lanes: f64,
    /// Use NaN for missing directions. An explicit zero is meaningful.
    pub tags: Lanes,
}

#[derive(Clone, Copy, Default, Debug)]
pub struct Generated {
    pub link: bool,
    pub oneway: Option<f64>,
    pub count: Option<u8>,
}

fn integer(value: f64) -> Option<u8> {
    ((0.0..=12.0).contains(&value) && value.fract() == 0.).then_some(value as u8)
}

fn positive(value: f64) -> Option<u8> {
    integer(value).filter(|&k| k > 0)
}

impl Way<'_> {
    fn direct(&self, oneway: Option<f64>) -> Option<u8> {
        if let Some(k) = positive(self.tags.total)
            .or_else(|| positive(self.lane_count.unwrap_or(self.osm_lanes)))
        {
            return Some(k);
        }
        let [f, b, both] = self.tags.directions.map(integer);
        match oneway {
            Some(d) => (if d > 0. { f } else { b }).filter(|&k| k > 0),
            None => positive(f64::from(f? + b? + both.unwrap_or(0))),
        }
    }

    fn highway(&self, link: bool) -> Option<i64> {
        if link || matches!(self.junction, "roundabout" | "circular") {
            return None;
        }
        match self.class {
            "motorway" => Some(1),
            "trunk" => Some(2),
            _ => None,
        }
    }

    /// Count a joined way, its original OSM tags, the generated count
    /// and all lane parts when deciding whether to repair mapped widths.
    pub fn width_evidence(
        &self,
        generated: Generated,
        pre_split: f64,
        parts: impl IntoIterator<Item = Lanes>,
    ) -> Option<u8> {
        widths::evidence(
            [
                self.osm_lanes,
                self.tags.total,
                self.lane_count.unwrap_or(0.),
                pre_split,
                f64::from(generated.count.unwrap_or(0)),
            ],
            self.tags.directions,
            parts,
        )
    }
}

/// Origin is the first raw lon/lat of the layer, including multipart
/// features. No endpoint or connector work when all highways have counts.
pub fn generate(
    origin: [f64; 2],
    ways: &[Way<'_>],
    oneway: &[Rule],
    subclasses: &[Rule<&str>],
    connectors: &[Rule<&str>],
) -> Result<Vec<Generated>, &'static str> {
    let mut out = vec![Generated::default(); ways.len()];
    let mut winners = vec![usize::MAX; ways.len()];
    widths::select(&mut winners, oneway, &[], |i, v| out[i].oneway = Some(v))?;
    widths::select(&mut winners, subclasses, &[], |i, v| {
        out[i].link = v == "link"
    })?;
    drop(winners);
    let mut missing = false;
    for (w, result) in ways.iter().zip(&mut out) {
        result.link |= w.subclass == "link";
        result.count = w.direct(result.oneway);
        missing |= result.count.is_none() && w.highway(result.link).is_some();
    }
    if !missing {
        return Ok(out);
    }
    let mut graph = chains::Chains::new(
        origin,
        [111320. * libm::cos(origin[1].to_radians()), 110574.],
    );
    for (i, (w, result)) in ways.iter().zip(&out).enumerate() {
        if let (Some(class), Some(line)) = (w.highway(result.link), w.line) {
            graph.add(i, class, result.oneway.unwrap_or(0.), line.iter().copied())?;
        }
    }
    let mut counts: Vec<_> = out.iter().map(|r| r.count).collect();
    graph.fill(
        &mut counts,
        connectors.iter().map(|r| {
            (
                r.feature,
                f64::from(r.start),
                r.value.trim_end_matches('\0'),
            )
        }),
    );
    for (r, k) in out.iter_mut().zip(counts) {
        r.count = k;
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;
    fn way(line: &[[f64; 2]], count: f64) -> Way<'_> {
        Way {
            class: "trunk",
            subclass: "",
            junction: "",
            line: Some(line),
            lane_count: None,
            osm_lanes: count,
            tags: Lanes {
                total: f64::NAN,
                directions: [f64::NAN; 3],
            },
        }
    }

    #[test]
    fn direct_counts_and_width_evidence_use_different_precedence() {
        let mut w = way(&[], 5.);
        w.lane_count = Some(f64::NAN);
        w.tags.directions = [2., f64::NAN, 1.];
        assert_eq!(w.direct(None), None);
        assert_eq!(w.direct(Some(1.)), Some(2));
        w.tags.directions[1] = 0.;
        assert_eq!(w.direct(None), Some(3));
        w.tags.total = 1.;
        let g = generate([0.; 2], std::slice::from_ref(&w), &[], &[], &[]).unwrap()[0];
        assert_eq!(g.count, Some(1));
        assert_eq!(w.width_evidence(g, 4., []), Some(5));
    }

    #[test]
    fn agreeing_distinct_ends_required_and_a_link_cannot_fill_a_gap() {
        let mut ways = [
            way(&[[0., 0.], [0.001, 0.]], 3.),
            way(&[[0.001, 0.], [0.002, 0.]], f64::NAN),
            way(&[[0.002, 0.], [0.003, 0.]], 3.),
        ];
        let gap = |w: &[Way<'_>], sub: &[Rule<&str>], con: &[Rule<&str>]| {
            generate([0.; 2], w, &[], sub, con).unwrap()[1].count
        };
        let left = Rule {
            feature: 0,
            start: 1.,
            end: 1.,
            value: "joint",
        };
        let right = Rule {
            feature: 1,
            start: 0.,
            end: 0.,
            value: "joint\0",
        };
        assert_eq!(gap(&ways, &[], &[left, left, right]), Some(3));
        assert_eq!(
            gap(
                &ways,
                &[],
                &[
                    left,
                    Rule {
                        value: "separate",
                        ..right
                    }
                ]
            ),
            None
        );
        assert_eq!(
            gap(
                &ways,
                &[Rule {
                    value: "link",
                    ..right
                }],
                &[]
            ),
            None
        );
        ways[2].osm_lanes = 4.;
        assert_eq!(gap(&ways, &[], &[]), None);
    }
}
