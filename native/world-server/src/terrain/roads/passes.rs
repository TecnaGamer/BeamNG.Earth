//! The rules between a road's lanes, surface and town test and its final spec
//! are the Python server's own. Here the layer's typed values become theirs.
use super::{
    bends::kernel as bends,
    dimensions::{self, formulas as width, Road},
    levels::np_sum,
    specs::Spec,
    surfaces::Kind,
    widths::Values,
};

#[rustfmt::skip]
#[path = "../../../../earthfast/src/specs/passes.rs"]
mod shared;
pub(super) use shared::*;

/// Paved and cobbled roads are built up.
pub(super) fn rules() -> Rules<'static> {
    Rules {
        widths: &dimensions::rules().0,
        built: [true, true, false, false],
    }
}

impl Values {
    pub(super) fn mapped(self) -> Mapped {
        Mapped {
            rule: self.width,
            osm: self.osm_width.is_finite().then_some(self.osm_width),
        }
    }
}

/// A rural-looking spec with nothing but the road's own values.
pub(super) fn plain(road: Road<'_>, width: f64, median: Option<f64>) -> Sp {
    Sp {
        width,
        w32: false,
        kind: road.kind as i8,
        urban: road.urban,
        cls: rules().widths.class_of(road.class),
        oneway: road.oneway,
        dir: 0,
        kmh: None,
        gap: None,
        median,
        lanes: road.lanes.map(i64::from),
        surf: -1,
        link: road.link,
        sides: -1,
        parking: true,
        mountain: false,
    }
}

impl<'a> Spec<'a> {
    pub(super) fn shared(&self) -> Sp {
        Sp {
            dir: self.direction.into(),
            kmh: self.kmh,
            gap: self.gap,
            surf: self.token,
            sides: self.sides,
            parking: self.parking,
            mountain: self.mountain,
            ..plain(self.road, self.width, self.median)
        }
    }

    pub(super) fn from_shared(class: &'a str, sp: Sp) -> Self {
        const KINDS: [Kind; 4] = [Kind::Paved, Kind::Cobble, Kind::Gravel, Kind::Dirt];
        Self {
            road: Road {
                class,
                kind: KINDS[sp.kind as usize],
                urban: sp.urban,
                oneway: sp.oneway,
                lanes: sp.lanes.map(|n| n as u8),
                link: sp.link,
            },
            width: sp.width,
            direction: sp.dir as i8,
            kmh: sp.kmh,
            gap: sp.gap,
            median: sp.median,
            token: sp.surf,
            sides: sp.sides,
            parking: sp.parking,
            mountain: sp.mountain,
        }
    }
}
