//! Client capability dependencies. Resolve these in protocol order so that
//! tracker changes are visible to subsequent service queries. An old client
//! must never trigger a provider lookup for a feature it did not advertise.

#[derive(Default)]
pub struct Offer {
    pub flat: bool,
    pub geo: bool,
    pub traffic: bool,
    pub deck_pieces: bool,
    pub swap_gen: bool,
    pub roads: bool,
    pub patch: bool,
    pub far: bool,
    pub pack: bool,
    pub horizon: bool,
    pub turbines: bool,
    pub plants: bool,
    pub ready_set: bool,
    pub deck_guard: bool,
    pub global: bool,
}

#[derive(Default, Eq, PartialEq, Debug, Copy, Clone)]
pub struct Far {
    pub geo: bool,
    pub pack: bool,
    pub horizon: bool,
}

#[derive(Default, Eq, PartialEq, Debug, Copy, Clone)]
pub struct Roads {
    pub geo: bool,
    pub pieces: bool,
}

impl Roads {
    /// When the old tracker remains active it needs fresh skins on both
    /// transitions between incremental road patches and complete reskins.
    pub fn reskin(self, previous: Roads, old_patch: bool, patch: bool) -> bool {
        self.geo && previous.geo && old_patch != patch
    }
}

pub trait Session {
    type Error;
    fn vegetation(&mut self, flat: bool, geo: bool) -> Result<(), Self::Error>;
    fn traffic_available(&self) -> Result<bool, Self::Error>;
    fn traffic(&mut self, capable: bool) -> Result<(), Self::Error>;
    fn swap_gen(&mut self, enabled: bool) -> Result<(), Self::Error>;
    fn roads_available(&self) -> Result<bool, Self::Error>;
    fn roads(&mut self, mode: Roads, patch: bool) -> Result<(), Self::Error>;
    fn far_available(&self) -> Result<bool, Self::Error>;
    fn horizon_available(&self) -> Result<bool, Self::Error>;
    fn far(&mut self, mode: Far) -> Result<(), Self::Error>;
    fn turbines(&mut self, geo: bool) -> Result<(), Self::Error>;
    fn plants_available(&self) -> Result<bool, Self::Error>;
    fn plants(&mut self, geo: bool) -> Result<(), Self::Error>;
    fn terrain(&mut self, ready_set: bool, deck_guard: bool) -> Result<(), Self::Error>;
    fn global_available(&self) -> Result<bool, Self::Error>;
    fn global(&mut self, geo: bool) -> Result<(), Self::Error>;
}

/// Read the protocol's distinct boolean, integer-only and numeric
/// comparisons from either a decoded wire message or the legacy adapter.
pub trait ClientFields {
    type Error;
    fn flag(&self, key: &str) -> Result<bool, Self::Error>;
    fn exact_one(&self, key: &str) -> Result<bool, Self::Error>;
    fn matches(&self, key: &str, version: u32) -> Result<bool, Self::Error>;
    fn version(&self, key: &str) -> Result<bool, Self::Error>;
}

impl Offer {
    pub fn read<F: ClientFields>(f: &F) -> Result<Self, F::Error> {
        Ok(Self {
            flat: f.flag("vegFlat")?,
            geo: f.version("geoTiles")?,
            traffic: f.version("trafficVisuals")?,
            deck_pieces: f.exact_one("deckPieces")?,
            swap_gen: f.matches("swapGen", 1)?,
            roads: f.version("roadGeo")?,
            patch: f.exact_one("roadPatch")?,
            far: f.version("farGeo")?,
            pack: f.version("farPack")?,
            horizon: f.version("farHz")?,
            turbines: f.version("turbineGeo")?,
            plants: f.version("plantGeo")?,
            ready_set: f.matches("readySet", 1)?,
            deck_guard: f.version("deckGuard")?,
            global: f.version("globalFar")?,
        })
    }

    pub fn negotiate<S: Session>(
        &self,
        s: &mut S,
        geo_enabled: bool,
        packs_enabled: bool,
    ) -> Result<(), S::Error> {
        let geo = geo_enabled && self.geo;
        s.vegetation(self.flat, geo)?;
        s.traffic(geo && self.traffic && s.traffic_available()?)?;
        s.swap_gen(self.swap_gen)?;
        let road_geo = geo && self.roads && s.roads_available()?;
        s.roads(
            Roads {
                geo: road_geo,
                pieces: self.deck_pieces,
            },
            road_geo && self.patch,
        )?;
        let far = road_geo && self.far && s.far_available()?;
        s.far(Far {
            geo: far,
            pack: far && self.pack && packs_enabled,
            horizon: far && self.horizon && s.horizon_available()?,
        })?;
        // The power and turbine layers have their own grids.
        s.turbines(self.turbines)?;
        s.plants(self.plants && s.plants_available()?)?;
        s.terrain(self.ready_set, self.deck_guard)?;
        s.global(geo && self.global && s.global_available()?)
    }
}

/// A new handshake never starts traffic work. Only the explicit enable
/// message can do that, and only a reset from an enabled client clears routes.
pub fn traffic_request(capable: bool, enabled: bool, reset: bool) -> (bool, bool) {
    let on = capable && enabled;
    (on, on && reset)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn patch_transitions_require_an_active_road_grid() {
        for from in [false, true] {
            for to in [false, true] {
                let previous = Roads {
                    geo: from,
                    pieces: false,
                };
                let next = Roads {
                    geo: to,
                    pieces: true,
                };
                assert_eq!(next.reskin(previous, false, true), from && to);
                assert_eq!(next.reskin(previous, true, false), from && to);
                assert!(!next.reskin(previous, true, true));
            }
        }
    }

    #[test]
    fn a_reset_requires_explicit_opt_in_on_a_capable_connection() {
        for capable in [false, true] {
            for enabled in [false, true] {
                assert_eq!(
                    traffic_request(capable, enabled, false),
                    (capable && enabled, false)
                );
                assert_eq!(
                    traffic_request(capable, enabled, true),
                    (capable && enabled, capable && enabled)
                );
            }
        }
    }

    #[derive(Default)]
    struct TestSession {
        geo: bool,
        traffic: bool,
        roads: Roads,
        far: Far,
        global: bool,
        plants: bool,
        road_service: bool,
    }

    impl Session for TestSession {
        type Error = ();
        fn vegetation(&mut self, _: bool, geo: bool) -> Result<(), ()> {
            self.geo = geo;
            Ok(())
        }
        fn traffic_available(&self) -> Result<bool, ()> {
            assert!(self.geo);
            Ok(true)
        }
        fn traffic(&mut self, capable: bool) -> Result<(), ()> {
            self.traffic = capable;
            Ok(())
        }
        fn swap_gen(&mut self, _: bool) -> Result<(), ()> {
            Ok(())
        }
        fn roads_available(&self) -> Result<bool, ()> {
            assert!(self.geo);
            Ok(self.road_service)
        }
        fn roads(&mut self, mode: Roads, patch: bool) -> Result<(), ()> {
            assert_eq!(mode.geo, patch);
            self.roads = mode;
            Ok(())
        }
        fn far_available(&self) -> Result<bool, ()> {
            assert!(self.roads.geo);
            Ok(true)
        }
        fn horizon_available(&self) -> Result<bool, ()> {
            assert!(self.roads.geo);
            Ok(true)
        }
        fn far(&mut self, mode: Far) -> Result<(), ()> {
            self.far = mode;
            Ok(())
        }
        fn turbines(&mut self, _: bool) -> Result<(), ()> {
            Ok(())
        }
        fn plants_available(&self) -> Result<bool, ()> {
            Ok(true)
        }
        fn plants(&mut self, geo: bool) -> Result<(), ()> {
            self.plants = geo;
            Ok(())
        }
        fn terrain(&mut self, _: bool, _: bool) -> Result<(), ()> {
            Ok(())
        }
        fn global_available(&self) -> Result<bool, ()> {
            assert!(self.geo);
            Ok(true)
        }
        fn global(&mut self, geo: bool) -> Result<(), ()> {
            self.global = geo;
            Ok(())
        }
    }

    #[test]
    fn disabled_grids_never_query_dependent_providers() {
        let offer = Offer {
            geo: true,
            roads: true,
            patch: true,
            traffic: true,
            far: true,
            pack: true,
            horizon: true,
            global: true,
            plants: true,
            ..Offer::default()
        };
        let mut s = TestSession::default();
        offer.negotiate(&mut s, false, true).unwrap();
        assert!(s.plants);
        assert!(!s.geo && !s.roads.geo && !s.traffic && !s.global);
        offer.negotiate(&mut s, true, true).unwrap();
        assert!(s.traffic && s.global);
        assert!(!s.roads.geo && !s.far.geo);
        s.road_service = true;
        offer.negotiate(&mut s, true, false).unwrap();
        assert!(s.far.geo && s.far.horizon && !s.far.pack);
        offer.negotiate(&mut s, true, true).unwrap();
        assert!(s.far.pack);
        Offer::default().negotiate(&mut s, true, true).unwrap();
        assert_eq!(s.far, Far::default());
        assert!(!s.roads.geo && !s.global && !s.plants && !s.traffic);
    }
}
