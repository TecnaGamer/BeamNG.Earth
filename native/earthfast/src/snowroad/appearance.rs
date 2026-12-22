//! Weather effects on pavement, lane markings, bridge decks and sidewalks.
use crate::snow::{self, RoadOut, CLASSES};

pub const ZONES: usize = 3;
pub const Z_LANE: usize = 0;
pub const Z_TRACK: usize = 1;
pub const Z_EDGE: usize = 2;
/// (class, zone) slots of the ground photo's road mask: texel value 1 + zone * CLASSES + class (0: not a road)
pub const SLOTS: usize = CLASSES * ZONES;
pub const NO_CLASS: u8 = 255;

/// Plow class P0..P4 of a road class name (roads.Spec.cls: OpenStreetMap's highway value, links folded in) (plan 2.7).
pub fn plow_class(cls: &str) -> u8 {
    let c = cls.strip_suffix("_link").unwrap_or(cls);
    match c {
        "motorway" | "trunk" => 0,
        "primary" | "secondary" => 1,
        "tertiary" | "unclassified" | "road" | "unknown" | "" => 2,
        "residential" | "living_street" => 3,
        _ => 4,
    }
}

/// The shares (eighths of the ground's cover) a road keeps in its lanes, wheel tracks and at its edge, from its row:
/// condition, wheel-track progress (permille) and the edge's condition. Loose snow is white where nobody drives and
/// packed grey in the tracks; packed snow polishes darker in them; a dusting or slush is churned to wet black tracks;
/// the edge holds what the plow and the traffic threw aside, never less than the lanes.
pub fn zone_shares(cond: u8, track: i64, edge_cond: u8) -> [i64; ZONES] {
    let lane = snow::road_share(cond);
    let t = track.clamp(0, 1000);
    let tr = match cond {
        snow::LOOSE => 8 - (t * 4 + 500) / 1000,
        snow::PACKED => 6 - (t * 4 + 500) / 1000,
        snow::PACKED_ICY => 5 - (t * 3 + 500) / 1000,
        snow::DUSTING => 5 - (t * 5 + 500) / 1000,
        snow::SLUSH => 3 - (t * 3 + 500) / 1000,
        _ => 0,
    };
    let edge = match edge_cond {
        snow::LOOSE => 8,
        snow::DUSTING => 6,
        snow::SLUSH => 5,
        snow::PACKED => 6,
        _ => 0,
    };
    [lane, tr.clamp(0, lane), edge.max(lane)]
}

/// Permille of a road's paint that shows (markings, crossings): hidden as the lanes' snow covers it, but the tracks
/// keep it readable (half of what shows there). cover: the ground's cover 0..8 (the photo's shares multiply it).
pub fn marking_vis(shares: &[i64; ZONES], cover: i64) -> i64 {
    let c = cover.clamp(0, 8);
    let lane = shares[Z_LANE] * c; // 0..64
    let track = shares[Z_TRACK] * c;
    let v_lane = (64 - lane) * 1000 / 64;
    let v_track = (64 - track) * 500 / 64;
    v_lane.max(v_track).clamp(0, 1000)
}

/// Typical carriageway width per class (dm): the snow a plow moves comes from this width (banks per side).
pub const ROAD_W_DM: [i64; CLASSES] = [110, 90, 75, 70, 50];
/// Bank bin lower edges (mm of bank height): 1 from 15 cm, 2 from 45 cm, 3 from 80 cm, 4 from 1.25 m; drawn at
/// BANK_DRAW_MM (plan 3.3: 0.3, 0.6, 1.0, 1.5 m).
pub const BANK_EDGE_MM: [i64; 4] = [150, 450, 800, 1250];
pub const BANK_DRAW_MM: [i64; 5] = [0, 300, 600, 1000, 1500];

/// A bank's height (mm) from the kernel's banks (0.01 mm of water plowed off a class's lanes): per side half the
/// width's snow at 400 kg/m3, piled in a rounded ridge of cross-section ~1.5 h^2 (its base 2.4 h).
pub fn bank_height_mm(banks: i64, class: usize) -> i64 {
    let w = ROAD_W_DM[class.min(CLASSES - 1)];
    // volume per metre of edge, mm2: (banks / 100 mm water) * (w / 2 dm * 100 mm) / 0.4
    let vol = banks.max(0) * w * 50 / 100 * 10 / 4;
    snow::isqrt(vol * 2 / 3)
}

/// The bank bin 0..4 of a height (mm), moving from prev (-1: none) only when the height passes an edge by 15 %.
pub fn bank_bin(h_mm: i64, prev: i64) -> i64 {
    let raw = BANK_EDGE_MM.iter().filter(|&&e| h_mm >= e).count() as i64;
    if !(0..=4).contains(&prev) {
        return raw;
    }
    let mut b = prev;
    while b < 4 && h_mm * 100 >= BANK_EDGE_MM[b as usize] * 115 {
        b += 1;
    }
    while b > 0 && h_mm * 100 < BANK_EDGE_MM[(b - 1) as usize] * 85 {
        b -= 1;
    }
    b
}

/// The dirt bin 0..2 (white, grey, brown-black) of a bank by the hours since the last snowfall: full in 3 days beside
/// salted roads, a step cleaner on the unsalted ones [R1].
pub fn dirt_bin(age_h: i64, salted: bool) -> i64 {
    let d = if age_h < 24 {
        0
    } else if age_h < 72 {
        1
    } else {
        2
    };
    if salted {
        d
    } else {
        (d - 1).max(0)
    }
}

/// Sidewalk states (plan 2.8).
pub const W_COVERED: i64 = 0;
pub const W_TRAMPLED: i64 = 1;
pub const W_SHOVELLED: i64 = 2;
pub const W_CLEAR: i64 = 3;
pub const W_ICY: i64 = 4;
/// Sidewalk slots: S0 town centre / main streets, S1 residential frontages cleared, S1 left, S2 unmaintained.
pub const WALKS: usize = 4;

/// The sidewalks' (state, cover 0..8) per slot from the ground's depth (0.1 mm), cover 0..8, hours since the last
/// snowfall, crust and air temperature (0.01 degC): S0 cleared within 4 h (trampled before), S1's cleared frontages
/// within 12 h, the rest trampled to a path in 6 h, S2 trampled after a day; a cleared walk refreezes icy below 0 degC
/// with a crust. Never whiter than the ground.
pub fn walk_states(
    depth: i64,
    cover: i64,
    age_h: i64,
    crust: bool,
    t_air: i64,
) -> [[i64; 2]; WALKS] {
    let c = cover.clamp(0, 8);
    if depth < 5 || c == 0 {
        return [[W_CLEAR, 0]; WALKS];
    }
    let cleared = |after: i64, before: [i64; 2]| -> [i64; 2] {
        if age_h >= after {
            if crust && t_air < 0 {
                [W_ICY, 2.min(c)]
            } else {
                [W_SHOVELLED, 1.min(c)]
            }
        } else {
            before
        }
    };
    let s0 = cleared(4, [W_TRAMPLED, 5]);
    let s1c = cleared(12, [W_TRAMPLED, 6]);
    let s1u = if age_h >= 6 {
        [W_TRAMPLED, 7]
    } else {
        [W_COVERED, 8]
    };
    let s2 = if age_h >= 24 {
        [W_TRAMPLED, 7]
    } else {
        [W_COVERED, 8]
    };
    let mut out = [s0, s1c, s1u, s2];
    for o in out.iter_mut() {
        o[1] = o[1].min(c);
    }
    out
}

/// The road look of a state, for the mod and the photos.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Look {
    pub shares: [[i64; ZONES]; CLASSES], // ground photo: eighths per class and zone
    pub deck_shares: [[i64; ZONES]; CLASSES], // bridge decks
    pub marking: [i64; CLASSES],         // permille of the paint shown
    pub deck_cover: [i64; CLASSES],      // permille of a deck's surface under snow
    pub walks: [[i64; 2]; WALKS],        // (state, cover 0..8)
    pub bank_bin: [i64; CLASSES],
    pub dirt: [i64; CLASSES],
}

/// The look of a state: road rows (P0..P4 then the bridges), the ground's depth (0.1 mm), cover, age (h), crust, air
/// temperature, the regime, the previous bank bins (-1: none; hysteresis).
#[allow(clippy::too_many_arguments, reason = "existing snow kernel and road-state callers share this signature")]
pub fn look(
    roads: &[RoadOut],
    depth: i64,
    cover: i64,
    age_h: i64,
    crust: bool,
    t_air: i64,
    regime: i64,
    prev_banks: &[i64],
) -> Look {
    let mut l = Look::default();
    let c = cover.clamp(0, 8);
    for k in 0..CLASSES {
        let r = roads.get(k).copied().unwrap_or_default();
        l.shares[k] = zone_shares(r.cond, r.track, r.edge_cond);
        let b = roads.get(CLASSES + k).copied().unwrap_or(r);
        l.deck_shares[k] = zone_shares(b.cond, b.track, b.edge_cond);
        l.marking[k] = marking_vis(&l.shares[k], c);
        l.deck_cover[k] = l.deck_shares[k][Z_LANE] * c * 1000 / 64;
        let banks = if snow::plowed_class(regime, k) {
            r.banks
        } else {
            0
        };
        let prev = prev_banks.get(k).copied().unwrap_or(-1);
        l.bank_bin[k] = if c == 0 {
            0
        } else {
            bank_bin(bank_height_mm(banks, k), prev)
        };
        l.dirt[k] = dirt_bin(age_h, snow::salted_class(regime, k));
    }
    l.walks = walk_states(depth, c, age_h, crust, t_air);
    l
}
