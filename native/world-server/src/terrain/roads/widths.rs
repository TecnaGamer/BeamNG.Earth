//! Numeric inputs to road specs, including width repair before choosing the
//! longest rule. Retain original rule order and f32 span arithmetic.
use super::{attributes::Row, dimensions::widest};

#[derive(Clone, Copy, Default)]
pub struct Lanes {
    pub total: f64,
    /// Forward, backward and both ways. Zero means no contribution.
    pub directions: [f64; 3],
}

fn count(value: f64) -> u8 {
    if (1.0..=12.0).contains(&value) && value.fract() == 0.0 {
        value as u8
    } else {
        0
    }
}

impl Lanes {
    fn most(self) -> u8 {
        let total: u8 = self.directions.into_iter().map(count).sum();
        count(self.total).max(if total <= 12 { total } else { 0 })
    }
}

/// Include the OSM count, total tag, lane_count, pre-split maximum and
/// generated count. A merged way can have more lanes on just one part.
pub fn evidence(
    counts: [f64; 5],
    directions: [f64; 3],
    parts: impl IntoIterator<Item = Lanes>,
) -> Option<u8> {
    let at_way = Lanes {
        total: counts[0],
        directions,
    }
    .most();
    let best = counts[1..]
        .iter()
        .copied()
        .map(count)
        .chain(parts.into_iter().map(Lanes::most))
        .fold(at_way, u8::max);
    (best > 0).then_some(best)
}

#[derive(Clone, Copy)]
pub struct Rule<T = f64> {
    pub feature: usize,
    pub start: f32,
    pub end: f32,
    pub value: T,
}

#[derive(Default)]
pub struct Rules<'a> {
    pub widths: &'a [Rule],
    pub oneway: &'a [Rule],
    pub speed_kmh: &'a [Rule],
}

#[derive(Clone, Copy)]
pub struct Feature<'a> {
    /// A known road class, or None for other subtypes and unknown codes.
    class: Option<&'a str>,
    pub link: bool,
    /// Pass NaN for absent numeric attributes. Keep raw widths until repair.
    pub osm_width: f64,
    pub osm_lanes: f64,
    pub osm_maxspeed: f64,
}

impl Row {
    pub fn measurements<'a>(
        self,
        styles: &[&'a str],
        link: bool,
        width: f64,
        lanes: f64,
        maxspeed: f64,
    ) -> Feature<'a> {
        let class = if self.road {
            styles.get(self.class as usize).copied()
        } else {
            None
        };
        Feature {
            class,
            link,
            osm_width: width,
            osm_lanes: lanes,
            osm_maxspeed: maxspeed,
        }
    }
}

#[derive(Clone, Copy, Debug)]
pub struct Values {
    /// Some(NaN) preserves rule presence, especially the one-way flag.
    pub width: Option<f64>,
    pub oneway: Option<f64>,
    pub speed_kmh: Option<f64>,
    pub osm_width: f64,
    pub osm_lanes: f64,
    pub osm_maxspeed: f64,
}

pub struct Resolved {
    pub values: Vec<Values>,
    pub rejected_rules: Vec<bool>,
    pub rejected_osm: Vec<bool>,
}

fn valid(value: f64, low: f64, high: f64) -> f64 {
    if (low..=high).contains(&value) {
        value
    } else {
        f64::NAN
    }
}

// Reuse one winner buffer across all three tables. A full sort would
// additionally allocate a permutation and spans for every row.
pub(super) fn select<T: Copy>(
    winners: &mut [usize],
    rules: &[Rule<T>],
    rejected: &[bool],
    mut assign: impl FnMut(usize, T),
) -> Result<(), &'static str> {
    winners.fill(usize::MAX);
    for (i, r) in rules.iter().enumerate() {
        let best = winners
            .get_mut(r.feature)
            .ok_or("road rule feature outside layer")?;
        if rejected.get(i) == Some(&true) {
            continue;
        }
        if *best != usize::MAX {
            let old = &rules[*best];
            let before = old.end - old.start;
            let after = r.end - r.start;
            // Descending span, first tie wins. NaN sorts last.
            if after.is_nan() || after <= before {
                continue;
            }
        }
        *best = i;
    }
    for (i, &j) in winners.iter().enumerate() {
        if j != usize::MAX {
            assign(i, rules[j].value);
        }
    }
    Ok(())
}

impl Rules<'_> {
    /// Consult lane evidence once per candidate, in layer order. Supply the
    /// home copy's answer when available, including a missing count there.
    /// The callback can report failure while loading a neighbouring cell.
    pub fn resolve(
        &self,
        features: &[Feature<'_>],
        repair: bool,
        mut lanes: impl FnMut(usize) -> Result<Option<u8>, &'static str>,
    ) -> Result<Resolved, &'static str> {
        let n = features.len();
        let mut values: Vec<_> = features
            .iter()
            .map(|r| Values {
                width: None,
                oneway: None,
                speed_kmh: None,
                osm_width: valid(r.osm_width, 2., 40.),
                osm_lanes: valid(r.osm_lanes, 1., 12.),
                osm_maxspeed: valid(r.osm_maxspeed, 5., 200.),
            })
            .collect();
        let mut winners = vec![usize::MAX; n];
        select(&mut winners, self.oneway, &[], |i, v| {
            values[i].oneway = Some(v)
        })?;
        select(&mut winners, self.speed_kmh, &[], |i, v| {
            values[i].speed_kmh = Some(v)
        })?;
        let mut rejected_rules = vec![false; self.widths.len()];
        let mut rejected_osm = vec![false; n];
        if repair {
            // Test the widest source on each feature against the smallest
            // plausible width. No per-row lookups into neighbouring cells.
            let mut limits: Vec<_> = features
                .iter()
                .map(|f| {
                    if f.osm_width.is_finite() {
                        f.osm_width
                    } else {
                        0.
                    }
                })
                .collect();
            for r in self.widths {
                let w = limits
                    .get_mut(r.feature)
                    .ok_or("road rule feature outside layer")?;
                if r.value.is_finite() {
                    *w = w.max(r.value);
                }
            }
            // Reuse the maxima as thresholds for the final mask.
            for (i, (f, w)) in features.iter().zip(&mut limits).enumerate() {
                let max = *w;
                *w = f64::INFINITY;
                let Some(class) = f.class else { continue };
                let one = values[i].oneway.is_some();
                let limit = |lanes| widest(class, lanes, one, f.link).unwrap_or(f64::INFINITY);
                if max <= limit(Some(1)) {
                    continue;
                }
                let evidence = lanes(i)?;
                // A divided road's half is mapped as wide as its roadway. Only
                // a ramp's width is compared with its own lanes.
                if one && !(f.link && evidence.is_some()) {
                    continue;
                }
                *w = match evidence {
                    Some(1..=12) => limit(evidence),
                    None if class == "trunk" && !f.link => limit(None),
                    None => continue,
                    _ => return Err("invalid lane evidence"),
                };
                if f.osm_width.is_finite() && f.osm_width > *w {
                    rejected_osm[i] = true;
                    values[i].osm_width = f64::NAN;
                }
            }
            for (r, bad) in self.widths.iter().zip(&mut rejected_rules) {
                *bad = r.value.is_finite() && r.value > limits[r.feature];
            }
        }
        select(&mut winners, self.widths, &rejected_rules, |i, v| {
            values[i].width = Some(v)
        })?;
        Ok(Resolved {
            values,
            rejected_rules,
            rejected_osm,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn limit(class: &str, lanes: u8) -> f64 {
        widest(class, Some(lanes), false, false).unwrap()
    }
    fn road(class: &str, osm_width: f64) -> Feature<'_> {
        Feature {
            class: Some(class),
            link: false,
            osm_width,
            osm_lanes: 1.5,
            osm_maxspeed: 201.,
        }
    }
    fn rule(value: f64, end: f32) -> Rule {
        Rule {
            feature: 0,
            start: 0.,
            end,
            value,
        }
    }

    #[test]
    fn counts_take_the_maximum_across_parts_without_rounding() {
        assert_eq!(
            evidence([f64::NAN, 0., 0.5, 13., -1.], [7., 6., 0.], []),
            None
        );
        assert_eq!(
            evidence(
                [1., 3., 2., 0., 4.],
                [2., 1., 1.],
                [
                    Lanes {
                        total: 2.,
                        directions: [4., 2., 1.]
                    },
                    Lanes {
                        total: 3.,
                        directions: [0.; 3]
                    }
                ]
            ),
            Some(7)
        );
        assert_eq!(evidence([1., 2., 3., 10., 4.], [4., 2., 1.], []), Some(10));
    }

    #[test]
    fn trunk_repair_preserves_links_and_skips_unnecessary_queries() {
        let wide = road("trunk", 30.5);
        let features = [
            wide,
            Feature { link: true, ..wide },
            road("primary", 8.),
            road("primary", 19.),
            road("primary", 28.),
            road("secondary", f64::INFINITY),
        ];
        let mut asked = Vec::new();
        let rows = [rule(30.5, 1.), rule(10., 0.25), rule(12., 0.25)];
        let rules = Rules {
            widths: &rows,
            ..Default::default()
        };
        let layer = rules
            .resolve(&features, true, |i| {
                asked.push(i);
                Ok((i == 3).then_some(4))
            })
            .unwrap();
        assert_eq!(asked, [0, 1, 3, 4]);
        assert_eq!(
            layer.rejected_osm,
            [true, false, false, false, false, false]
        );
        assert_eq!(layer.rejected_rules, [true, false, false]);
        assert_eq!(layer.values[0].width, Some(10.));
        assert!(layer.values[0].osm_width.is_nan() && layer.values[0].osm_maxspeed.is_nan());
        assert_eq!(layer.values[0].osm_lanes, 1.5);
        let off = rules.resolve(&features, false, |_| panic!()).unwrap();
        assert_eq!(off.values[0].width, Some(30.5));
        assert!(rules
            .resolve(&features, true, |_| Err("missing cell"))
            .is_err());
    }

    #[test]
    fn strict_width_bound_and_oneway_presence() {
        let bound = limit("trunk", 2);
        let f = road("trunk", bound);
        let g = road("trunk", bound.next_up());
        let r = Rules::default()
            .resolve(&[f, g], true, |i| {
                assert_eq!(i, 1);
                Ok(Some(1))
            })
            .unwrap();
        assert_eq!(r.rejected_osm, [false, true]);
        let flags = [rule(0., 1.)];
        let r = Rules {
            oneway: &flags,
            ..Default::default()
        }
        .resolve(&[g], true, |_| Ok(Some(1)))
        .unwrap();
        assert_eq!(r.values[0].oneway, Some(0.));
        assert!(!r.rejected_osm[0]);
        assert!(Rules {
            widths: &flags,
            ..Default::default()
        }
        .resolve(&[], false, |_| panic!())
        .is_err());
    }

    #[test]
    fn a_oneway_ramp_with_lanes_loses_a_right_of_way_width() {
        // Boston's Bowker Overpass: ramps mapped 33.5 m wide (110 ft).
        let street = road("primary", 33.5);
        let ramp = Feature {
            link: true,
            ..street
        };
        let flags = [0, 1, 2, 3].map(|feature| Rule {
            feature,
            ..rule(1., 1.)
        });
        let wide = [0, 1, 2, 3].map(|feature| Rule {
            feature,
            ..rule(33.5, 1.)
        });
        let rules = Rules {
            widths: &wide,
            oneway: &flags,
            ..Default::default()
        };
        // Two lanes: 1.6 * 2 * 3.3 m and two shoulders of 3 m. Seven lanes
        // could be this wide. Without lanes a one-way ramp keeps its width.
        let count = [Some(2), Some(7), None, Some(2)];
        let got = rules
            .resolve(&[ramp, ramp, ramp, street], true, |i| Ok(count[i]))
            .unwrap();
        assert_eq!(got.rejected_osm, [true, false, false, false]);
        assert_eq!(got.rejected_rules, [true, false, false, false]);
        assert_eq!(got.values[0].width, None);
        // One lane is enough for a one-way ramp, a two-way one has two.
        let bound: f64 = 1.6 * 3.3 + 6.;
        let ramps = [bound, bound.next_up()].map(|osm_width| Feature { osm_width, ..ramp });
        let rules = Rules {
            oneway: &flags[..2],
            ..Default::default()
        };
        let got = rules.resolve(&ramps, true, |_| Ok(Some(1))).unwrap();
        assert_eq!(got.rejected_osm, [false, true]);
        let got = Rules::default().resolve(&ramps, true, |_| panic!());
        assert_eq!(got.unwrap().rejected_osm, [false; 2]);
    }

    #[test]
    fn rule_span_is_subtracted_in_f32_and_missing_values_keep_presence() {
        let widths = [
            rule(5., 1.),
            Rule {
                start: -1e-9,
                ..rule(9., 1.)
            },
        ];
        let speeds = [rule(10., f32::NAN), rule(f64::NAN, 1.)];
        let layer = Rules {
            widths: &widths,
            speed_kmh: &speeds,
            ..Default::default()
        }
        .resolve(&[road("primary", 6.)], true, |_| panic!())
        .unwrap();
        assert_eq!(layer.values[0].width, Some(5.));
        assert!(layer.values[0].speed_kmh.unwrap().is_nan());
    }
}
