//! Stateful protocol 4 stream negotiation, independent of the game transport.
//! One Streams per socket. Handlers apply returned tracker changes before
//! sending the hello reply and use the negotiated modes on subsequent poses.
use crate::Message;
use earth_world::host::worldhello::{traffic_request, ClientFields, Far, Offer, Roads, Session};
use serde_json::Value;
use std::convert::Infallible;

/// Current wire versions, also used when echoing accepted capabilities.
pub(crate) fn version(name: &str) -> u32 {
    match name {
        "geoTiles" => 17,
        "trafficVisuals" => 2,
        "roadGeo" | "roadPatch" | "farGeo" | "farPack" | "farHz" | "turbineGeo" | "plantGeo"
        | "deckGuard" | "globalFar" => 1,
        _ => unreachable!("unknown stream version {name}"),
    }
}

struct Client<'a>(&'a Message);
impl ClientFields for Client<'_> {
    type Error = Infallible;
    fn flag(&self, key: &str) -> Result<bool, Infallible> {
        Ok(self.0.get(key) == Some(&Value::Bool(true)))
    }
    fn exact_one(&self, key: &str) -> Result<bool, Infallible> {
        Ok(self.0.get(key).and_then(Value::as_u64) == Some(1))
    }
    fn matches(&self, key: &str, expected: u32) -> Result<bool, Infallible> {
        // Existing clients may send Lua floating point versions or booleans.
        Ok(match self.0.get(key) {
            Some(Value::Bool(b)) => u32::from(*b) == expected,
            Some(Value::Number(n)) => n.as_f64() == Some(f64::from(expected)),
            _ => false,
        })
    }
    fn version(&self, key: &str) -> Result<bool, Infallible> {
        self.matches(key, version(key))
    }
}

/// Service readiness sampled by the host for this hello. A missing optional
/// service only disables the paths that depend on it.
#[derive(Default, Clone, Copy)]
pub struct Available {
    pub geo: bool,
    pub traffic: bool,
    pub roads: bool,
    pub road_state: bool,
    pub far: bool,
    pub packs: bool,
    pub horizon: bool,
    pub plants: bool,
    pub global: bool,
}

#[derive(Default, Clone, Copy, Debug, Eq, PartialEq)]
pub struct Changes {
    pub replace_vegetation: bool,
    pub reskin_roads: bool,
    pub drop_road_state: bool,
    pub replace_roads: bool,
    pub replace_far: bool,
}

#[derive(Default, Clone, Copy, Debug, Eq, PartialEq)]
pub struct Streams {
    pub flat: bool,
    pub geo: bool,
    pub traffic_capable: bool,
    pub traffic_on: bool,
    pub swap_gen: bool,
    pub roads: Roads,
    pub patch: bool,
    pub far: Far,
    pub turbines: bool,
    pub plants: bool,
    pub ready_set: bool,
    pub deck_guard: bool,
    pub global: bool,
}

impl Streams {
    pub fn hello(&mut self, msg: &Message, available: Available) -> Changes {
        let Ok(offer) = Offer::read(&Client(msg));
        let mut session = Negotiation {
            state: self,
            available,
            changes: Changes::default(),
        };
        let Ok(()) = offer.negotiate(&mut session, available.geo, available.packs);
        session.changes
    }

    /// Echo only accepted versions, in original order, without building a second JSON map.
    pub fn echo(&self) -> impl Iterator<Item = (&'static str, u32)> {
        [
            ("geoTiles", self.geo),
            ("trafficVisuals", self.traffic_capable),
            ("roadPatch", self.patch),
            ("roadGeo", self.roads.geo),
            ("farGeo", self.far.geo),
            ("farPack", self.far.pack),
            ("farHz", self.far.horizon),
            ("turbineGeo", self.turbines),
            ("plantGeo", self.plants),
            ("globalFar", self.global),
        ]
        .into_iter()
        .filter(|(_, on)| *on)
        .map(|(name, _)| (name, version(name)))
    }

    /// True asks the caller to clear both near and far traffic sent sets.
    pub fn traffic_visuals(&mut self, msg: &Message) -> bool {
        let f = Client(msg);
        let Ok(enabled) = f.flag("enabled");
        let Ok(reset) = f.flag("reset");
        let (on, clear) = traffic_request(self.traffic_capable, enabled, reset);
        self.traffic_on = on;
        clear
    }
}

struct Negotiation<'a> {
    state: &'a mut Streams,
    available: Available,
    changes: Changes,
}

impl Session for Negotiation<'_> {
    type Error = Infallible;
    fn vegetation(&mut self, flat: bool, geo: bool) -> Result<(), Infallible> {
        self.changes.replace_vegetation = self.state.geo != geo;
        self.state.flat = flat;
        self.state.geo = geo;
        Ok(())
    }
    fn traffic_available(&self) -> Result<bool, Infallible> {
        Ok(self.available.traffic)
    }
    fn traffic(&mut self, capable: bool) -> Result<(), Infallible> {
        self.state.traffic_capable = capable;
        self.state.traffic_on = false;
        Ok(())
    }
    fn swap_gen(&mut self, enabled: bool) -> Result<(), Infallible> {
        self.state.swap_gen = enabled;
        Ok(())
    }
    fn roads_available(&self) -> Result<bool, Infallible> {
        Ok(self.available.roads)
    }
    fn roads(&mut self, mode: Roads, patch: bool) -> Result<(), Infallible> {
        let s = &mut self.state;
        self.changes.replace_roads = s.roads != mode;
        if self.available.road_state {
            self.changes.reskin_roads = mode.reskin(s.roads, s.patch, patch);
            self.changes.drop_road_state = !patch;
        }
        s.patch = patch && self.available.road_state;
        s.roads = mode;
        Ok(())
    }
    fn far_available(&self) -> Result<bool, Infallible> {
        Ok(self.available.far)
    }
    fn horizon_available(&self) -> Result<bool, Infallible> {
        Ok(self.available.horizon)
    }
    fn far(&mut self, mode: Far) -> Result<(), Infallible> {
        self.changes.replace_far = self.state.far != mode;
        self.state.far = mode;
        Ok(())
    }
    fn turbines(&mut self, geo: bool) -> Result<(), Infallible> {
        self.state.turbines = geo;
        Ok(())
    }
    fn plants_available(&self) -> Result<bool, Infallible> {
        Ok(self.available.plants)
    }
    fn plants(&mut self, geo: bool) -> Result<(), Infallible> {
        self.state.plants = geo;
        Ok(())
    }
    fn terrain(&mut self, ready_set: bool, deck_guard: bool) -> Result<(), Infallible> {
        self.state.ready_set = ready_set;
        self.state.deck_guard = deck_guard;
        Ok(())
    }
    fn global_available(&self) -> Result<bool, Infallible> {
        Ok(self.available.global)
    }
    fn global(&mut self, geo: bool) -> Result<(), Infallible> {
        self.state.global = geo;
        Ok(())
    }
}
