//! Climate and leaf-type rules shared by canopy, mapped and scattered plants.
//! Raster I/O is supplied by the caller. Samples stay in input order.
pub type Bounds = [f64; 4];

pub fn inside([s, w, n, e]: Bounds, lat: f64, lon: f64) -> bool {
    lat >= s && lat <= n && lon >= w && lon <= e
}

pub fn conifer_share(lat: f64, lon: f64) -> f64 {
    let a = lat.abs();
    let share = if lon < -100. {
        0.7
    } else if a > 45. {
        0.6
    } else {
        0.2
    };
    if lat > 24. && lon > -170. && lon < -50. {
        return share;
    }
    if lat > 30. && lat < 46. && lon > -10. && lon < 40. {
        0.3
    } else if a < 23.5 {
        0.02
    } else if a < 35. {
        0.08
    } else if a <= 45. {
        0.2
    } else {
        share
    }
}

pub struct Climate {
    pub med: Bounds,
    pub river: Bounds,
    pub desert: Bounds,
    pub med_classes: Vec<u8>,
    pub desert_classes: Vec<u8>,
    pub zones: [u8; 3],
}

#[derive(Default)]
struct Queries {
    lat: Vec<f64>,
    lon: Vec<f64>,
    index: Vec<usize>,
}

impl Queries {
    fn push(&mut self, i: usize, lat: f64, lon: f64) {
        self.index.push(i);
        self.lat.push(lat);
        self.lon.push(lon);
    }
}

impl Climate {
    pub fn classify<E>(
        &self,
        lat: &[f64],
        lon: &[f64],
        river: Option<&[bool]>,
        med_only: bool,
        mut sample: impl FnMut(Vec<f64>, Vec<f64>) -> Result<Vec<u8>, E>,
    ) -> Result<Vec<u8>, E> {
        let [med_zone, river_zone, desert_zone] = self.zones;
        let mut out = vec![0; lat.len()];
        let mut med = Queries::default();
        let mut desert = Queries::default();
        for (i, (&a, &b)) in lat.iter().zip(lon).enumerate() {
            if inside(self.med, a, b) {
                med.push(i, a, b)
            }
            if !med_only {
                if river.is_some_and(|r| r[i]) && inside(self.river, a, b) {
                    out[i] = river_zone
                }
                if inside(self.desert, a, b) {
                    desert.push(i, a, b)
                }
            }
        }
        // Climate queries are conditional. Mediterranean species take
        // priority over river banks, and the hot desert fills only unset zones.
        for (q, classes, zone) in [
            (med, &self.med_classes, med_zone),
            (desert, &self.desert_classes, desert_zone),
        ] {
            if !q.index.is_empty() {
                let codes = sample(q.lat, q.lon)?;
                for (i, c) in q.index.into_iter().zip(codes) {
                    if (zone == med_zone || out[i] == 0) && classes.contains(&c) {
                        out[i] = zone
                    }
                }
            }
        }
        Ok(out)
    }
}

// The NZ curves have short, strictly increasing knots. Interpolate in the
// same order as dnp.interp, returning exact samples at knots and either end.
fn interpolate<const N: usize, const M: usize>(
    x: f64,
    xs: &[f64; N],
    ys: &[[f64; M]; N],
) -> [f64; M] {
    let j = xs.partition_point(|v| *v < x);
    if j == N {
        return ys[N - 1];
    }
    if j == 0 || xs[j] == x {
        return ys[j];
    }
    let i = j - 1;
    std::array::from_fn(|k| {
        let slope = (ys[j][k] - ys[i][k]) / (xs[j] - xs[i]);
        (x - xs[i]) * slope + ys[i][k]
    })
}

pub struct NewZealand {
    pub bounds: Bounds,
    pub groups: [u8; 6],
    pub trees: [u8; 4],
    pub shrubs: [u8; 2],
    pub built: u8,
    pub latitudes: [f64; 5],
    pub mix: [[f64; 4]; 5],
    pub north_south: [f64; 2],
    pub town: [f64; 2],
    pub palm_limit: f64,
}

impl NewZealand {
    #[allow(clippy::too_many_arguments)]
    pub fn species(
        &self,
        group: u8,
        lat: f64,
        lon: f64,
        cover: u8,
        u: f64,
        town_u: f64,
        leaf: bool,
    ) -> u8 {
        if !inside(self.bounds, lat, lon) {
            return group;
        }
        let [dec, con, shrub, dry_shrub, rock, dry_rock] = self.groups;
        let [broad, evergreen, pine, _] = self.trees;
        let a = lat.abs();
        if group == dry_rock {
            return rock;
        }
        if group == shrub || group == dry_shrub {
            let [north] = interpolate(a, &self.north_south, &[[1.], [0.]]);
            return if u < north {
                self.shrubs[0]
            } else {
                self.shrubs[1]
            };
        }
        if group != dec && group != con {
            return group;
        }
        if leaf && group == con {
            return pine;
        }
        if cover == self.built {
            let [keep] = interpolate(a, &self.north_south, &[[self.town[0]], [self.town[1]]]);
            if town_u < keep {
                return dec;
            }
        }
        let mix = interpolate(a, &self.latitudes, &self.mix);
        if leaf {
            return if u < mix[0] / (mix[0] + mix[1]) {
                broad
            } else {
                evergreen
            };
        }
        let mut sum = 0.;
        // Equality starts the next interval. Clamp the last interval even
        // if rounding leaves the four shares a fraction short of one.
        let mut index = 0;
        for share in &mix[..3] {
            sum += share;
            index += usize::from(u >= sum);
        }
        self.trees[index]
    }

    pub fn replace_high_palms(&self, groups: &mut [u8], indices: &[usize], heights: &[f64]) {
        for (&i, &z) in indices.iter().zip(heights) {
            if z > self.palm_limit {
                groups[i] = self.trees[1]
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn climate() -> Climate {
        Climate {
            med: [28., -10.5, 46.5, 42.],
            river: [42., -10., 60., 30.],
            desert: [22., -120., 38.5, -98.],
            med_classes: vec![8, 9, 10],
            desert_classes: vec![4],
            zones: [1, 2, 3],
        }
    }
    fn nz() -> NewZealand {
        NewZealand {
            bounds: [-47.6, 166., -34., 179.],
            groups: [0, 1, 2, 3, 4, 5],
            trees: [6, 7, 8, 9],
            shrubs: [10, 11],
            built: 50,
            latitudes: [36., 39.5, 42.5, 43.5, 45.5],
            mix: [
                [0.65, 0.12, 0.15, 0.08],
                [0.45, 0.35, 0.15, 0.05],
                [0.20, 0.60, 0.18, 0.02],
                [0.15, 0.67, 0.18, 0.],
                [0.05, 0.75, 0.20, 0.],
            ],
            north_south: [36., 45.5],
            town: [0.1, 0.35],
            palm_limit: 300.,
        }
    }

    #[test]
    fn climate_samples_follow_input_order_with_zone_priority() {
        let mut calls = 0;
        let out = climate()
            .classify(
                &[22., 42., 46.5, 60., 38.5, 0.],
                &[-120., -10., 30., 30., -98., 0.],
                Some(&[true; 6]),
                false,
                |a, b| -> Result<_, ()> {
                    calls += 1;
                    if calls == 1 {
                        assert_eq!(a, [42., 46.5]);
                        assert_eq!(b, [-10., 30.]);
                        Ok(vec![8, 15])
                    } else {
                        assert_eq!(a, [22., 38.5]);
                        assert_eq!(b, [-120., -98.]);
                        Ok(vec![4, 7])
                    }
                },
            )
            .unwrap();
        assert_eq!(calls, 2);
        assert_eq!(out, [3, 1, 2, 2, 0, 0]);
    }
    #[test]
    fn unused_rasters_and_failed_samples() {
        let c = climate();
        assert_eq!(
            c.classify(&[24.], &[-119.], None, true, |_, _| Err("no data"))
                .unwrap(),
            [0]
        );
        assert_eq!(
            c.classify(&[24.], &[-119.], None, false, |_, _| Err("no data")),
            Err("no data")
        );
    }
    #[test]
    fn region_and_climate_cutoffs() {
        assert_eq!(conifer_share(24., -115.), 0.08);
        assert_eq!(conifer_share(25., -115.), 0.7);
        assert_eq!(conifer_share(39., -100.), 0.2);
        assert_eq!(conifer_share(45., 0.), 0.3);
        assert_eq!(conifer_share(46., 0.), 0.6);
        assert_eq!(conifer_share(-23.5, 10.), 0.08);
    }
    #[test]
    fn nz_exact_thresholds_and_mapped_leaves() {
        let n = nz();
        assert_eq!(n.species(0, -36., 166., 10, 0.65, 1., false), 7);
        assert_eq!(n.species(0, -36., 166., 10, 0.99, 1., false), 9);
        assert_eq!(n.species(0, -36., 166., 10, 0.99, 1., true), 7);
        assert_eq!(n.species(0, -36., 166., 50, 0.99, 0., true), 0);
        assert_eq!(n.species(1, -36., 166., 50, 0.99, 0., true), 8);
        assert_eq!(n.species(3, -47.6, 179., 10, 0.5, 0., false), 11);
        assert_eq!(n.species(3, -47.6, 179.1, 10, 0.5, 0., false), 3);
    }
    #[test]
    fn high_palms_only() {
        let mut groups = [9, 8, 9, 9];
        nz().replace_high_palms(&mut groups, &[0, 2, 3], &[300., 300.01, f64::NAN]);
        assert_eq!(groups, [9, 8, 7, 9]);
    }
}
