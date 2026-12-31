//! Parameters for provisional road corridors. The caller resolves map tags,
//! street context and configuration once. Dimensions and spacing are metres.
use super::flatten::{Road, Settings};

#[derive(Clone, Copy, Debug)]
pub struct Walk {
    pub width: f64,
    pub setback: f64,
}

#[derive(Clone, Copy, Debug)]
pub struct Spec<'a> {
    pub cls: &'a str,
    pub kind: &'a str,
    pub width: f64,
    pub urban: bool,
    pub oneway: bool,
    pub walk: f64,
    pub kmh: Option<f64>,
    pub gap: Option<f64>,
    pub link: bool,
    /// None when unmapped, Some(false) when explicitly empty.
    pub sides: Option<bool>,
    pub mountain: bool,
    /// An empty street context still overrides the mapped sides.
    pub street: Option<&'a [Walk]>,
}

impl<'a> Spec<'a> {
    pub fn new(cls: &'a str, kind: &'a str, width: f64, urban: bool) -> Self {
        Self {
            cls,
            kind,
            width,
            urban,
            oneway: false,
            walk: 2.5,
            kmh: None,
            gap: None,
            link: false,
            sides: None,
            mountain: false,
            street: None,
        }
    }

    fn built(&self) -> bool {
        matches!(self.kind, "paved" | "cobble")
    }

    pub fn limited_access(&self) -> bool {
        (self.link && matches!(self.cls, "motorway" | "trunk"))
            || (self.oneway
                && matches!(self.cls, "primary" | "trunk")
                && self.kmh.is_some_and(|v| v > 73.))
    }

    pub fn arterial(&self) -> bool {
        self.oneway
            && !self.limited_access()
            && match self.kmh {
                Some(v) => v <= 73.,
                None => self.gap.is_some_and(|metres| metres <= 150.),
            }
    }

    fn sidewalk_class(&self) -> bool {
        matches!(
            self.cls,
            "residential" | "tertiary" | "secondary" | "primary" | "unclassified" | "living_street"
        ) || (self.cls == "trunk" && (!self.oneway || self.arterial()))
    }

    pub fn has_sidewalks(&self) -> bool {
        if let Some(walks) = self.street {
            return walks.iter().any(|w| w.setback == 0.);
        }
        if let Some(mapped) = self.sides {
            return self.built() && mapped;
        }
        if self.oneway && self.kmh.is_some_and(|v| v >= 80.) {
            return false;
        }
        self.built() && self.urban && !self.limited_access() && self.sidewalk_class()
    }

    /// Grading reserves a flat edge for several road classes even where
    /// the sidewalk itself is absent. The ordering follows grading.shoulder.
    pub fn shoulder(&self) -> f64 {
        if !self.built() {
            return 0.;
        }
        if self.mountain {
            return 0.5;
        }
        if let Some(walks) = self.street {
            if let Some(width) = walks
                .iter()
                .filter(|w| w.setback == 0.)
                .map(|w| w.width + 0.5)
                .reduce(|a, b| if b > a { b } else { a })
            {
                return width;
            }
            if self.urban {
                return 1.;
            }
        }
        if !self.urban
            && matches!(
                self.cls,
                "residential" | "service" | "unclassified" | "living_street"
            )
        {
            return 1.;
        }
        if self.sidewalk_class() {
            self.walk + 0.5
        } else {
            1.
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Params {
    pub core: f64,
    pub sigma: f64,
    pub median_m: f64,
    pub rank: f64,
}

impl Params {
    pub fn road(self, points: Vec<[f64; 2]>) -> Road {
        Road {
            points,
            core: self.core,
            sigma: self.sigma,
            median_m: self.median_m,
            rank: self.rank,
        }
    }
}

/// Values supplied by the server at startup. A policy can be reused for
/// every road part and terrain block in a session.
#[derive(Clone, Copy, Debug)]
pub struct Policy {
    /// Roads below trunk keep the land's crests and dips ("Roads follow the
    /// land", BNE_ROAD_FOLLOW).
    pub follow: bool,
    /// So do motorways and trunks, by their class's speed, but no driveway
    /// or lane without a class ("Revamped roads", BNE_ROAD_LIDAR). follow
    /// goes before it.
    pub follow_lidar: bool,
    pub sigma_major: f64,
    pub dirt_sigma: f64,
    pub dirt_sigma_coarse: f64,
    pub median_m: f64,
    pub join_grade: f64,
    pub blend_pow: f64,
    pub blur_m: f64,
}

impl Default for Policy {
    fn default() -> Self {
        Self {
            follow: false,
            follow_lidar: false,
            sigma_major: 40.,
            dirt_sigma: 6.,
            dirt_sigma_coarse: 16.,
            median_m: 24.,
            join_grade: 0.04,
            blend_pow: 2.,
            blur_m: 3.,
        }
    }
}

impl Policy {
    fn follows(&self, s: &Spec<'_>) -> bool {
        if self.follow {
            return !matches!(s.cls, "motorway" | "trunk");
        }
        self.follow_lidar
            && matches!(
                s.cls,
                "motorway"
                    | "trunk"
                    | "primary"
                    | "secondary"
                    | "tertiary"
                    | "unclassified"
                    | "residential"
            )
    }

    pub fn profile_median(&self, s: &Spec<'_>) -> f64 {
        if !s.built() {
            10.
        } else if self.follows(s) && !matches!(s.cls, "motorway" | "trunk") && self.median_m > 8. {
            // Their long median takes the bridges out of the elevation.
            8.
        } else {
            self.median_m
        }
    }

    pub fn profile_sigma(&self, s: &Spec<'_>, coarse: bool) -> f64 {
        if !s.built() {
            if coarse {
                return if self.dirt_sigma_coarse < 8. {
                    8.
                } else {
                    self.dirt_sigma_coarse
                };
            }
            return match s.cls {
                "motorway" | "trunk" | "primary" | "secondary" | "tertiary" => 8.,
                "unclassified" => 16.,
                "residential" => 14.,
                "service" | "living_street" => 12.,
                _ => self.dirt_sigma,
            };
        }
        if self.follows(s) {
            if s.link {
                return 8.;
            }
            return match s.cls {
                "motorway" => 15.,
                "trunk" => 14.,
                "primary" => 12.,
                "secondary" => 9.,
                "tertiary" => 6.,
                "unclassified" => 5.,
                _ => 4.,
            };
        }
        if s.link {
            return 12.;
        }
        match s.cls {
            "motorway" | "trunk" | "primary" => 12_f64.max(self.sigma_major),
            "secondary" => 25.,
            "tertiary" => 20.,
            "unclassified" => 16.,
            "residential" => 14.,
            _ => 12.,
        }
    }

    pub fn params(&self, s: &Spec<'_>) -> Params {
        let rank: f64 = match s.cls {
            "motorway" => 9.,
            "trunk" => 8.,
            "primary" => 7.,
            "secondary" => 6.,
            "tertiary" => 5.,
            "unclassified" => 4.,
            "residential" => 3.,
            "living_street" => 2.,
            "service" => 1.,
            _ => 0.,
        };
        Params {
            core: s.width / 2. + s.shoulder(),
            sigma: self.profile_sigma(s, false),
            median_m: self.profile_median(s),
            rank: if s.link { (rank - 0.5).max(0.) } else { rank },
        }
    }

    pub fn settings(&self, x0: f64, y0: f64, sq: f64) -> Settings {
        Settings {
            x0,
            y0,
            sq,
            t_min: 5.,
            t_max: 12.,
            slope_run: 2.,
            step: 2.,
            join_reach: 3.,
            join_max_dz: 1.5,
            join_grade: self.join_grade,
            join_taper: 40.,
            join_ease_min: 30.,
            blend_r: 4.,
            blend_pow: self.blend_pow,
            blur_m: self.blur_m,
        }
    }

    pub fn grid(&self, xs: &[f64], ys: &[f64]) -> Option<Settings> {
        let x0 = *xs.first()?;
        Some(self.settings(x0, *ys.first()?, xs.get(1).map_or(1., |x| x - x0)))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn speed_limit_precedes_gap_on_divided_trunks() {
        let mut s = Spec::new("trunk", "paved", 8., true);
        s.oneway = true;
        s.gap = Some(150.);
        assert!(s.arterial() && s.has_sidewalks());
        s.gap = Some(151.);
        assert!(!s.arterial());
        s.kmh = Some(73.);
        assert_eq!(s.shoulder(), 3.);
        s.kmh = Some(73.01);
        assert!(s.limited_access() && !s.has_sidewalks());
        assert_eq!(s.shoulder(), 1.);
        s.link = true;
        s.kmh = Some(20.);
        assert!(s.limited_access() && !s.arterial());
    }

    #[test]
    fn attached_walks_override_mapped_sides_but_mountains_keep_narrow_shoulders() {
        let mut s = Spec::new("secondary", "cobble", 6., true);
        s.oneway = true;
        s.kmh = Some(80.);
        assert!(!s.has_sidewalks());
        s.sides = Some(true);
        assert!(s.has_sidewalks());
        s.street = Some(&[]);
        assert!(!s.has_sidewalks());
        assert_eq!(s.shoulder(), 1.);
        s.sides = Some(false);
        s.street = Some(&[
            Walk {
                width: 1.,
                setback: 0.,
            },
            Walk {
                width: 2.,
                setback: -0.,
            },
            Walk {
                width: 6.,
                setback: 1.,
            },
        ]);
        assert!(s.has_sidewalks());
        assert_eq!(s.shoulder(), 2.5);
        s.mountain = true;
        assert_eq!(s.shoulder(), 0.5);
        s.kind = "gravel";
        assert!(s.has_sidewalks());
        assert_eq!(s.shoulder(), 0.);
    }

    #[test]
    fn smoothing_respects_follow_mode_links_and_soft_surfaces() {
        let p = Policy::default();
        let mut s = Spec::new("primary", "paved", 7., false);
        assert_eq!(
            p.params(&s),
            Params {
                core: 6.5,
                sigma: 40.,
                median_m: 24.,
                rank: 7.
            }
        );
        let p = Policy {
            follow: true,
            dirt_sigma_coarse: 3.,
            ..p
        };
        s.link = true;
        assert_eq!(
            p.params(&s),
            Params {
                core: 6.5,
                sigma: 8.,
                median_m: 8.,
                rank: 6.5
            }
        );
        s.cls = "residential";
        s.kind = "gravel";
        assert_eq!(
            p.params(&s),
            Params {
                core: 3.5,
                sigma: 14.,
                median_m: 10.,
                rank: 2.5
            }
        );
        assert_eq!(p.profile_sigma(&s, true), 8.);
        s.cls = "track";
        let r = p.params(&s).road(vec![[0., 0.], [4., 3.]]);
        assert_eq!((r.rank, r.sigma), (0., 6.));
    }

    #[test]
    fn roads_as_the_lidar_shows_them_include_the_big_ones() {
        let lidar = Policy {
            follow_lidar: true,
            ..Policy::default()
        };
        let both = Policy {
            follow: true,
            ..lidar
        };
        // (sigma, median) with the lidar, with both switches, with neither.
        for (class, link, with, either, without) in [
            ("motorway", false, (15., 24.), (40., 24.), (40., 24.)),
            ("motorway", true, (8., 24.), (12., 24.), (12., 24.)),
            ("trunk", false, (14., 24.), (40., 24.), (40., 24.)),
            ("primary", false, (12., 8.), (12., 8.), (40., 24.)),
            ("residential", false, (4., 8.), (4., 8.), (14., 24.)),
            ("service", false, (12., 24.), (4., 8.), (12., 24.)),
        ] {
            let mut s = Spec::new(class, "paved", 7., false);
            s.link = link;
            for (policy, expected) in [(lidar, with), (both, either), (Policy::default(), without)]
            {
                let p = policy.params(&s);
                assert_eq!((p.sigma, p.median_m), expected, "{class} {link}");
            }
        }
    }

    #[test]
    fn first_lattice_step_and_session_overrides() {
        let p = Policy {
            join_grade: 0.09,
            blend_pow: 3.,
            blur_m: 0.,
            ..Default::default()
        };
        let g = p.grid(&[-4., -2., 0.], &[9.]).unwrap();
        assert_eq!((g.x0, g.y0, g.sq, g.step), (-4., 9., 2., 2.));
        assert_eq!((g.join_grade, g.blend_pow, g.blur_m), (0.09, 3., 0.));
        assert_eq!(p.grid(&[0.], &[1.]).unwrap().sq, 1.);
        assert!(p.grid(&[0.], &[]).is_none());
    }
}
