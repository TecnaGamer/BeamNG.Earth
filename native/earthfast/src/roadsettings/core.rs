//! Changes to one setting can invalidate several independent trackers.
//! A reset replaces the signs tracker, a content change only refreshes it.
#[derive(Clone, Copy, Debug, PartialEq)]
pub(super) enum Setting {
    Reset,
    Highways,
    Directions,
    RoadSigns,
    Towns,
    Wear,
    Junctions,
    Gas,
}
use Setting::*;
impl Setting {
    pub(super) fn parse(kind: &str) -> Option<Self> {
        Some(match kind {
            "roads_reset" => Reset,
            "highway_signs" => Highways,
            "direction_signs" => Directions,
            "road_signs" => RoadSigns,
            "town_signs" => Towns,
            "road_wear" => Wear,
            "german_junctions" => Junctions,
            "gas_stations" => Gas,
            _ => return None,
        })
    }
    pub(super) fn setter(self) -> Option<&'static str> {
        Some(match self {
            Directions => "set_dirs",
            RoadSigns => "set_rsigns",
            Towns => "set_towns",
            Wear => "set_road_wear",
            Junctions => "set_dej",
            Gas => "set_gas_stations",
            Reset | Highways => return None,
        })
    }
    pub(super) fn field(self) -> Option<&'static str> {
        Some(match self {
            Directions => "dirs_on",
            RoadSigns => "rsigns_on",
            Towns => "towns_on",
            Junctions => "dej_on",
            Gas => "gas_stations",
            _ => return None,
        })
    }
    pub(super) fn roads(self) -> bool {
        matches!(self, Reset | Wear | Towns | Junctions | Gas)
    }
    pub(super) fn refresh_signs(self) -> bool {
        matches!(self, Directions | RoadSigns | Towns | Junctions)
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn tracker_scopes() {
        assert_eq!(Setting::parse("set_towns"), None);
        assert!(!Directions.roads() && Directions.refresh_signs());
        assert!(Gas.roads() && !Gas.refresh_signs());
        assert!(Junctions.roads() && Junctions.refresh_signs());
        assert!(Towns.roads() && Towns.refresh_signs());
        assert!(Reset.roads() && !Reset.refresh_signs());
    }
}
