//! The snow kernel (winter W1, BNE_WINTER; ~/bnge-tests/winterplan/PLAN.md sections 2.1-2.10, 4.1): an hourly state
//! machine for the snow on open ground, on the forest floor and on roads by plow class (bridge decks as their own
//! variant), from one forcing record per UTC hour. The road model keeps loose snow, packed snow, an ice film, a water
//! film, salt, frost, wheel-track progress and the banks; it gives one condition per class (dry ... packed ice) that the
//! mod turns into ground-model values (winter.lua). Snow never enters plans, cell facts or the decision archives: the
//! state is applied live.
//!
//! Integers only. Temperatures in 0.01 degC, water (SWE, films, salt) in 0.01 mm, depths in 0.1 mm, density in kg/m3,
//! wind in 0.1 m/s, shortwave in W/m2, albedo in 1e-5. exp comes from fixed tables, no float and no libm, so the same
//! input gives the same bytes on every platform (the 1e-12 ARM / AVX differences of 2026-11-18 cannot happen here).
//! `selftest` hashes the states of a long random forcing series: tools and tests compare it across Linux / Windows.
//!
//! Pure: `state = f(forcing records, hour, site)`. No clock, no network, no global state.

/// Forcing record layout (one per UTC hour, NF i32 fields). MISSING where a source has no value.
pub const NF: usize = 14;
pub const F_T2M: usize = 0; // air temperature 2 m, 0.01 degC
pub const F_TD: usize = 1; // dew point 2 m, 0.01 degC
pub const F_TW: usize = 2; // wet-bulb 2 m, 0.01 degC (MISSING: T - (T - Td) / 3)
pub const F_PRECIP: usize = 3; // precipitation in the hour (liquid equivalent), 0.01 mm
pub const F_SNOWWE: usize = 4; // the model's snowfall water equivalent in the hour, 0.01 mm (MISSING: our own split)
pub const F_WIND: usize = 5; // wind 10 m, 0.1 m/s
pub const F_SW: usize = 6; // shortwave down, W/m2 (the hour's mean)
pub const F_TSURF: usize = 7; // soil / surface temperature at 0 cm, 0.01 degC (MISSING: the air's)
pub const F_ZFREEZE: usize = 8; // freezing-level height, m above sea level (MISSING: the default lapse rate)
pub const F_DEPTH: usize = 9; // the model's snow depth, mm (only the window's first hour is read: the pack's seed)
pub const F_RH: usize = 10; // relative humidity, %
pub const F_HOUR: usize = 11; // local hour 0..23 (traffic, day / night)
pub const F_MONTH: usize = 12; // month 1..12 (the sun's height on slopes)
pub const F_CLOUD: usize = 13; // cloud cover, %
pub const MISSING: i32 = i32::MIN;

/// Road conditions (the snowstate message's names: CONDITION_NAMES, winter.lua's slot table).
pub const DRY: u8 = 0;
pub const DAMP: u8 = 1;
pub const WET: u8 = 2;
pub const SALT_WET: u8 = 3;
pub const FROST: u8 = 4;
pub const BLACK_ICE: u8 = 5;
pub const ICE: u8 = 6;
pub const WET_ICE: u8 = 7;
pub const SLUSH: u8 = 8;
pub const DUSTING: u8 = 9;
pub const LOOSE: u8 = 10;
pub const PACKED: u8 = 11;
pub const PACKED_ICY: u8 = 12;
pub const CONDITION_NAMES: [&str; 13] = ["dry", "damp", "wet", "salt_wet", "frost", "black_ice", "ice", "wet_ice",
                                         "slush", "dusting", "loose", "packed", "packed_icy"];

/// Plow classes P0..P4 (motorway/trunk, primary/secondary, tertiary, residential, service/track) and the bridge variant.
pub const CLASSES: usize = 5;
/// Daily traffic per class (vehicles a day, both directions) [R1, from memory there].
pub const AADT: [i64; CLASSES] = [60_000, 15_000, 3_000, 500, 50];
/// Share of the day's traffic per local hour, permille (sums to 1000) [guess: a typical weekday curve].
pub const DAY_CURVE: [i64; 24] = [10, 6, 4, 4, 6, 14, 36, 64, 68, 56, 53, 55, 57, 58, 61, 68, 76, 77, 65, 50, 39, 32,
                                  24, 17];
/// Hours between plow passes per class while the trigger depth lies (the bare-lane targets: P0 3 h ... P3 24-36 h,
/// P4 never) [R1: MnDOT].
pub const CYCLE_H: [i32; CLASSES] = [3, 6, 12, 30, i32::MAX];
/// A pre-treatment / plow-pass salt dose, 0.01 mm of melt capacity [guess].
pub const SALT_DOSE: i32 = 300;
/// Hours a grit spread keeps working [guess].
pub const GRIT_H: i32 = 48;

/// The pack's elevation bands round the cell's own ground (m) [guess: the plan fixes 8 bands, not their spacing].
pub const BAND_DZ: [i32; 8] = [-300, -150, 0, 150, 300, 600, 1000, 1500];
/// Depth bin lower edges, 0.1 mm: D1 dusting from 0.5 mm, D2 1 cm, D3 5 cm, D4 15 cm, D5 30 cm, D6 60 cm (plan 2.4).
pub const BIN_EDGE: [i32; 7] = [0, 5, 100, 500, 1500, 3000, 6000];

// 51.3 * exp(T / 2.59) kg/m3 x 100 at T = -30 .. +5 degC in 0.5 degC steps (Hedstrom and Pomeroy's new-snow density
// less its 67.9 floor; generated once with Python's math.exp and rounded: no runtime exp)
const DENS_T: [i32; 71] = [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 2, 2, 2, 3, 3, 4, 5, 6, 7, 9, 11, 13,
                           16, 19, 23, 28, 34, 41, 50, 61, 73, 89, 108, 131, 159, 193, 234, 283, 344, 417, 506, 614,
                           744, 903, 1095, 1328, 1611, 1954, 2370, 2875, 3487, 4229, 5130, 6222, 7547, 9155, 11104,
                           13469, 16337, 19815, 24035, 29153, 35361];
// 1 - exp(-passes / 120), permille, at passes = 0, 12, 24 ... 1200 (wheel tracks show after 50-200 passes [R1])
const TRACK_T: [i32; 101] = [0, 95, 181, 259, 330, 393, 451, 503, 551, 593, 632, 667, 699, 727, 753, 777, 798, 817,
                             835, 850, 865, 878, 889, 900, 909, 918, 926, 933, 939, 945, 950, 955, 959, 963, 967, 970,
                             973, 975, 978, 980, 982, 983, 985, 986, 988, 989, 990, 991, 992, 993, 993, 994, 994, 995,
                             995, 996, 996, 997, 997, 997, 998, 998, 998, 998, 998, 998, 999, 999, 999, 999, 999, 999,
                             999, 999, 999, 999, 999, 1000, 1000, 1000, 1000, 1000, 1000, 1000, 1000, 1000, 1000, 1000,
                             1000, 1000, 1000, 1000, 1000, 1000, 1000, 1000, 1000, 1000, 1000, 1000, 1000];
// How much a 25-degree slope facing the equator gains (and one facing the pole loses) of the flat ground's sun,
// permille, by |latitude| band 0-20 / 20-35 / 35-50 / 50-60 / 60+ [guess, from the sun's noon height]
const ASPECT_MAX: [i64; 5] = [150, 350, 550, 650, 700];
// ... scaled by how low the sun stands that month, permille, January .. December, northern hemisphere
const WINTERNESS: [i64; 12] = [1000, 800, 550, 300, 150, 50, 50, 150, 300, 550, 800, 1000];

fn clamp(v: i64, lo: i64, hi: i64) -> i64 {
    v.max(lo).min(hi)
}

/// Linear interpolation in a table sampled every `step` from `x0` (clamped to its ends).
fn table(t: &[i32], x0: i64, step: i64, x: i64) -> i64 {
    let r = clamp(x - x0, 0, step * (t.len() as i64 - 1));
    let i = (r / step) as usize;
    let f = r % step;
    if i + 1 >= t.len() {
        return t[t.len() - 1] as i64;
    }
    t[i] as i64 + (t[i + 1] as i64 - t[i] as i64) * f / step
}

/// New-snow density kg/m3 at air temperature t (0.01 degC) and wind (0.1 m/s): 67.9 + 51.3 exp(T / 2.59), clamped
/// 50..150, plus wind packing: +8 kg/m3 per m/s over 4 m/s, at most +60 [R1 gives +60 above 5 m/s; a step that blunt
/// halved the depth of every breezy storm in the replay].
pub fn new_density(t: i64, wind: i64) -> i64 {
    let r = clamp(6790 + table(&DENS_T, -3000, 50, t), 5000, 15000) / 100;
    r + clamp((wind - 40) * 8 / 10, 0, 60)
}

/// Wheel-track progress, permille: 1 - exp(-passes / 120).
pub fn track(passes: i64) -> i64 {
    table(&TRACK_T, 0, 12, passes)
}

/// Snow share of precipitation by wet-bulb temperature (0.01 degC), permille: all snow at or below 0 degC, none from
/// 1.5 degC, linear between [R1].
pub fn snow_share_wb(tw: i64) -> i64 {
    if tw <= 0 {
        1000
    } else if tw >= 150 {
        0
    } else {
        1000 - tw * 1000 / 150
    }
}

/// One hour's forcing at a site (downscaled from the cell, plan 2.3).
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Hour {
    pub t: i64,
    pub tw: i64,
    pub td: i64,
    pub tsurf: i64,
    pub snow: i64,
    pub rain: i64,
    pub wind: i64,
    pub sw: i64,
    pub rh: i64,
    pub cloud: i64,
    pub hour: i64,
    pub month: i64,
}

/// A site: its ground elevation (m), the forcing cell's (m), latitude x 100, built-up share (permille), forest or open,
/// and its aspect (-1 facing the pole, 0 flat, +1 facing the equator).
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Site {
    pub z: i32,
    pub z_cell: i32,
    pub lat_e2: i32,
    pub built: i32,
    pub forest: bool,
    pub aspect: i32,
}

fn field(r: &[i32], i: usize, default: i64) -> i64 {
    if r[i] == MISSING {
        default
    } else {
        r[i] as i64
    }
}

/// The lapse rate (0.01 degC per km) of a record: from its own freezing level, T / (z_freeze - z_cell), clamped
/// 3..8 K/km; 5.5 K/km without one or below freezing [R1; the clamp is the plan's guess].
pub fn lapse(r: &[i32], z_cell: i64) -> i64 {
    let t = field(r, F_T2M, 0);
    let zf = field(r, F_ZFREEZE, -100_000);
    if t > 0 && zf > z_cell + 50 {
        clamp(t * 1000 / (zf - z_cell), 300, 800)
    } else {
        550
    }
}

/// A record downscaled to a site (plan 2.3 steps 1, 3, 8: lapse rate, +6 % precipitation per 100 m (0.5..2.0), town
/// heat +1 degC times the built-up share; the snow share is the model's own split at the cell moved by the wet-bulb
/// shift to the site. Open-Meteo's snowfall water equivalent is ~0.7 of the precipitation even at -11 degC wet-bulb
/// (its fixed ratio again, the 2023 Minneapolis replay): the split is divided by 0.7. Without a split: wet-bulb only.
pub fn downscale(r: &[i32], s: &Site) -> Hour {
    let z_cell = s.z_cell as i64;
    let dz = s.z as i64 - z_cell;
    let shift = -lapse(r, z_cell) * dz / 1000 + s.built as i64 * 100 / 1000;
    let t_cell = field(r, F_T2M, 0);
    let td_cell = field(r, F_TD, t_cell - 300).min(t_cell);
    let tw_cell = if r[F_TW] == MISSING { t_cell - (t_cell - td_cell) / 3 } else { r[F_TW] as i64 };
    // (the model's 0 cm soil temperature is the soil's under a snowpack: it stayed +1.4 degC at Davos while the air
    // fell to -4 degC and 10 cm of snow came (2026-11-24 fixture); the surface the snow lands on is held within
    // 2.5 degC above the air)
    let tsurf_cell = field(r, F_TSURF, t_cell).min(t_cell + 250);
    let p = field(r, F_PRECIP, 0).max(0) * clamp(1000 + 60 * dz / 100, 500, 2000) / 1000;
    let tw = tw_cell + shift;
    let share = if r[F_SNOWWE] != MISSING && r[F_PRECIP] != MISSING && r[F_PRECIP] > 0 {
        let m = clamp(r[F_SNOWWE] as i64 * 1000 / r[F_PRECIP] as i64, 0, 1000);
        let m = (m * 10 / 7).min(1000); // (its 0.7 undone: all snow is 1; freezing rain, 0 snow, stays rain)
        clamp(m + snow_share_wb(tw) - snow_share_wb(tw_cell), 0, 1000)
    } else {
        snow_share_wb(tw)
    };
    let snow = p * share / 1000;
    Hour {
        t: t_cell + shift,
        tw,
        td: td_cell + shift,
        tsurf: tsurf_cell + shift,
        snow,
        rain: p - snow,
        wind: field(r, F_WIND, 0).max(0),
        sw: field(r, F_SW, 0).max(0),
        rh: clamp(field(r, F_RH, 80), 0, 100),
        cloud: clamp(field(r, F_CLOUD, 50), 0, 100),
        hour: clamp(field(r, F_HOUR, 12), 0, 23),
        month: clamp(field(r, F_MONTH, 1), 1, 12),
    }
}

/// The sun on a slope relative to flat ground, permille, for an aspect (-1 pole, 0 flat, +1 equator), latitude x 100
/// and month (plan 2.3 step 4, as a table by latitude band and month).
pub fn radiation_index(aspect: i32, lat_e2: i32, month: i64) -> i64 {
    if aspect == 0 {
        return 1000;
    }
    let la = (lat_e2 as i64).abs();
    let band = if la < 2000 { 0 } else if la < 3500 { 1 } else if la < 5000 { 2 } else if la < 6000 { 3 } else { 4 };
    let m = if lat_e2 >= 0 { month - 1 } else { (month + 5) % 12 };
    let a = ASPECT_MAX[band] * WINTERNESS[clamp(m, 0, 11) as usize] / 1000;
    if aspect > 0 {
        1000 + a
    } else {
        (1000 - a).max(150)
    }
}

/// The snowpack of open ground or the forest floor (plan 2.4).
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Ground {
    pub swe: i32,     // ice, 0.01 mm
    pub rho: i32,     // kg/m3 (0 without snow)
    pub liquid: i32,  // held water, 0.01 mm
    pub albedo: i32,  // 1e-5
    pub age: i32,     // hours since the last snowfall of 1 mm water or more
    pub cold: i32,    // hours in a row below 0 degC (refreeze)
    pub crust: bool,
}

pub const ALBEDO_FRESH: i64 = 85_000;
pub const ALBEDO_WET_FLOOR: i64 = 50_000;

impl Ground {
    /// Depth, 0.1 mm.
    pub fn depth(&self) -> i64 {
        if self.rho <= 0 {
            0
        } else {
            self.swe as i64 * 100 / self.rho as i64
        }
    }

    pub fn wet(&self) -> bool {
        self.liquid > 0
    }

    /// The water (0.01 mm) of the model's snow depth (mm, at the cell's elevation) moved to a site dz m above it:
    /// +15 % per 100 m above (at most 3x), -25 % per 100 m below [guess], at 250 kg/m3.
    fn seed_swe(depth_mm: i64, dz: i64) -> i64 {
        let f = if dz >= 0 { clamp(1000 + 150 * dz / 100, 1000, 3000) } else { clamp(1000 + 250 * dz / 100, 0, 1000) };
        depth_mm.max(0) * 25 * f / 1000
    }

    /// The window's first hour seeds the pack with the model's snow depth, moved to the site (seed_swe).
    pub fn seed(depth_mm: i64, dz: i64) -> Ground {
        let swe = Ground::seed_swe(depth_mm, dz);
        if swe <= 0 {
            return Ground { albedo: ALBEDO_FRESH as i32, ..Default::default() };
        }
        Ground { swe: swe as i32, rho: 250, liquid: 0, albedo: 70_000, age: 72, cold: 0, crust: false }
    }

    /// One hour (plan 2.4): rain or snow, new-snow density, contact melt under 1 cm, settling, degree-day plus
    /// shortwave melt above -2 degC, rain on snow, albedo ageing, refreeze into a crust, sublimation. rad: the sun
    /// on the slope, permille.
    pub fn step(&mut self, h: &Hour, forest: bool, rad: i64) {
        let mut snow = if forest { h.snow * 600 / 1000 } else { h.snow };
        let rain = h.rain;
        let rho_n = new_density(h.t, h.wind);
        // contact melt while the cover is under 1 cm: 0.3 mm per degC of surface an hour (~28 W/m2 per degC of ground
        // heat; the plan's 0.6 melted every flake of the 2026-11-24 Davos storm, whose model depth reached 19 cm); a
        // rate over 2.5 cm/h sticks up to +2 degC of surface [R1; the coefficient is a guess, the replay tunes it]
        let rate = snow * 100 / rho_n;
        let ts = if rate > 250 { if h.tsurf <= 200 { h.tsurf.min(0) } else { h.tsurf - 200 } } else { h.tsurf };
        let mut swe = self.swe as i64;
        let mut liquid = self.liquid as i64;
        let mut rho = self.rho as i64;
        if self.depth() < 100 && ts > 0 {
            let cm = 30 * ts / 100;
            let m_new = snow.min(cm);
            snow -= m_new;
            let m_old = swe.min(cm - m_new);
            swe -= m_old;
            liquid = (liquid + m_old).min(swe * 5 / 100);
        }
        if snow > 0 {
            let d_old = if rho > 0 { swe * 100 / rho } else { 0 };
            let d_new = snow * 100 / rho_n;
            swe += snow;
            rho = clamp(swe * 100 / (d_old + d_new).max(1), 50, 550);
            let a = self.albedo as i64;
            self.albedo = (a + (ALBEDO_FRESH - a) * snow.min(500) / 500) as i32;
            if snow >= 100 {
                self.age = 0;
                if snow >= 500 {
                    self.crust = false;
                }
            }
        }
        if swe <= 0 {
            *self = Ground { albedo: ALBEDO_FRESH as i32, cold: if h.t < 0 { self.cold + 1 } else { 0 }, ..Default::default() };
            return;
        }
        // rain on snow: into a pack below 0 degC it freezes (freezing rain, ice pellets: mass, no depth); else held as
        // water, with its heat: 0.0125 mm per mm of rain per degC [R1]
        if h.t < 0 && rain > 0 {
            let d = swe * 100 / rho.max(1);
            swe += rain;
            rho = clamp(swe * 100 / d.max(1), 50, 550);
        } else {
            liquid += rain;
        }
        let mut melt = rain * h.t.max(0) / 8000;
        if h.t > -200 {
            // degree-day 2.0 mm/degC/day (the forest 1.15) + 0.0108 mm per W h/m2 absorbed (latent heat of fusion),
            // half of it melting (the rest is lost to the cold pack and long-wave cooling: at full efficiency the
            // replay's packs went weeks early), ramped in from -2 to 0 degC; under trees 30 % of the sun reaches the
            // snow [R1 ranges; the split and the efficiency are tuned by tools/snowreplay.py]
            let ddf = if forest { 115 } else { 200 };
            let m_t = ddf * h.t.max(0) / 2400;
            let sun = if forest { h.sw * 300 / 1000 } else { h.sw };
            let absorbed = sun * (100_000 - self.albedo as i64) / 100_000 * rad / 1000;
            let ramp = clamp(h.t + 200, 0, 200);
            melt += m_t + absorbed * 108 / 100 * ramp / 400;
        }
        let melt = melt.min(swe);
        swe -= melt;
        liquid += melt;
        // sublimation 0.24 mm a day, five times that in wind over 8 m/s with humidity under 50 % [R1]
        let sub = if h.wind > 80 && h.rh < 50 { 5 } else { 1 };
        swe -= sub.min(swe);
        // water held up to 5 % of the SWE; two hours below 0 degC freeze it into a crust [guess]
        liquid = liquid.min(swe * 5 / 100).max(0);
        self.cold = if h.t < 0 { self.cold + 1 } else { 0 };
        if self.cold >= 2 && liquid > 0 {
            swe += liquid;
            liquid = 0;
            self.crust = true;
        }
        if swe <= 0 {
            *self = Ground { albedo: ALBEDO_FRESH as i32, cold: self.cold, ..Default::default() };
            return;
        }
        // settling: toward 300 kg/m3 over 72 h dry (slower in deep cold: 96 h below -5 degC, 144 h below -10), 400
        // over 24 h wet [R1; the cold steps are tuned by the replay]
        let wet = liquid > 0 || h.t > 0;
        let dry_tau = if h.t < -1000 { 144 } else if h.t < -500 { 96 } else { 72 };
        let (target, tau) = if wet { (400, 24) } else { (300, dry_tau) };
        if rho < target {
            rho += ((target - rho) / tau).max(1);
        }
        // albedo: dry -0.008 a day, wet toward 0.5 at 0.24 a day [R1]
        let a = self.albedo as i64;
        let a = if wet { a - (a - ALBEDO_WET_FLOOR).max(0) / 100 } else { a - 33 };
        self.albedo = clamp(a, 40_000, ALBEDO_FRESH) as i32;
        self.swe = swe as i32;
        self.liquid = liquid as i32;
        self.rho = rho as i32;
        self.age = (self.age + 1).min(1_000_000);
    }
}

/// Depth bin D0..D6 of a depth (0.1 mm), changing from `prev` (-1: none) only when the depth passes the edge by 15 %.
pub fn depth_bin(depth: i64, prev: i64) -> i64 {
    let raw = (1..7).rev().find(|&b| depth >= BIN_EDGE[b] as i64).unwrap_or(0) as i64;
    if !(0..=6).contains(&prev) {
        return raw;
    }
    let mut b = prev;
    if raw > prev {
        while b < 6 && depth * 100 >= BIN_EDGE[(b + 1) as usize] as i64 * 115 {
            b += 1;
        }
    } else if raw < prev {
        while b > 0 && depth * 100 < BIN_EDGE[b as usize] as i64 * 85 {
            b -= 1;
        }
    }
    b
}

/// Cover 0..8 (eighths of the ground white) from a depth (0.1 mm): patchy under 1 cm, full from 5 cm.
pub fn cover(depth: i64) -> i64 {
    if depth < BIN_EDGE[1] as i64 {
        0
    } else if depth < 100 {
        1 + depth * 3 / 100
    } else if depth < 500 {
        4 + (depth - 100) * 4 / 400
    } else {
        8
    }
}

/// The plow regime of a Koppen-Geiger class (Beck et al. 2023, 1-30; 0 the sea): M0 (no fleet) .. M4 (packed-snow
/// policy), by the mean days with snow on the ground that climate has (plan 2.7's table) [guess on the mapping].
pub fn regime_of_koppen(k: i64) -> i64 {
    match k {
        1..=4 | 6 | 8 | 12 => 0,         // tropical, hot deserts and steppes, hot-summer Mediterranean, Cwb highlands
        5 | 9 | 11 | 13 | 14 | 15 => 1,  // cold deserts, warm-summer Mediterranean, Cw, humid subtropical, maritime
        7 | 10 | 17 | 18 | 21 | 25 => 2, // cold steppes, Csc, Ds hot/warm summer, Dwa, Dfa
        16 | 19 | 20 | 22 | 26 => 3,     // subpolar oceanic, Dsc/Dsd, Dwb, Dfb
        23 | 24 | 27..=30 => 4,          // Dwc/Dwd, Dfc/Dfd, tundra, ice cap
        _ => 0,
    }
}

fn plowed(regime: i64, class: usize) -> bool {
    match regime {
        1 => class <= 1,
        2..=4 => class <= 3,
        _ => false,
    }
}

/// Whether a regime plows / salts a class (snowroad.rs: banks, their dirt).
pub fn plowed_class(regime: i64, class: usize) -> bool {
    plowed(regime, class)
}

pub fn salted_class(regime: i64, class: usize) -> bool {
    salted(regime, class)
}

fn salted(regime: i64, class: usize) -> bool {
    match regime {
        1 => class <= 1,
        2 => class <= 2,
        3 => class <= 1,
        4 => class == 0,
        _ => false,
    }
}

/// A road class's state (plan 2.7): loose snow in the lanes and at the edge, packed snow, ice and water films, salt,
/// frost, wheel-track passes and polish, hours since a plow pass, grit, banks.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Road {
    pub loose: i32,  // loose snow in the lanes, 0.01 mm water (depth at 100 kg/m3: the same number in 0.1 mm)
    pub edge: i32,   // loose snow at the edge (thrown aside, not driven on), 0.01 mm
    pub packed: i32, // packed snow, 0.01 mm (400 kg/m3)
    pub ice: i32,    // ice film, 0.01 mm
    pub water: i32,  // water film, 0.01 mm
    pub salt: i32,   // salt left, 0.01 mm of melt capacity
    pub frost: i32,  // hoar frost, 0.01 mm
    pub passes: i32, // vehicles since the last snowfall
    pub polish: i32, // vehicles over packed snow between -6 and 0 degC
    pub since_plow: i32,
    pub grit: i32,   // hours of grit left
    pub banks: i32,  // snow plowed or thrown aside, 0.01 mm
}

/// One road row of the output: condition, lane depth (0.1 mm), pavement temperature (0.01 degC), edge condition and
/// depth, grit, wheel-track progress (permille), banks (0.01 mm).
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct RoadOut {
    pub cond: u8,
    pub depth: i64,
    pub tp: i64,
    pub edge_cond: u8,
    pub edge_depth: i64,
    pub grit: bool,
    pub track: i64,
    pub banks: i64,
}

/// The pavement temperature of a class (plan 2.7): the surface's +1 degC by day, +0.5 above 500 vehicles an hour;
/// bridge decks 1 degC colder by day and 2 at night (no ground heat: they freeze first) [R1 offsets].
pub fn pavement(h: &Hour, veh: i64, bridge: bool) -> i64 {
    let day = h.sw > 20;
    let mut tp = h.tsurf + if day { 100 } else { 0 } + if veh > 500 { 50 } else { 0 };
    if bridge {
        tp -= if day { 100 } else { 200 };
    }
    tp
}

/// The water a drained pavement keeps, 0.01 mm: its macrotexture's (mean texture depth 0.5-1.2 mm on road asphalt, about
/// half of it held once the free film has run off).
pub const FILM_HOLD: i64 = 50;
/// The thinnest ice film (0.01 mm) on bare pavement that reads as black ice.
pub const BLACK_ICE_MIN: i64 = 5;
/// The least hoar frost (0.01 mm) that reads as frost.
const FROST_MIN: i64 = 3;
/// The sun's evaporation from a wet pavement: shortwave (W/m2) / this, 0.01 mm an hour (600 W/m2: 0.15 mm/h, the
/// Penman radiation term: Delta / (Delta + gamma) ~0.55 of the net radiation, ~40 % of it left after the pavement's own
/// heating, at 2.45 MJ/kg; at / 100 it was 0.06 mm/h).
pub const SUN_EVAP_DIV: i64 = 40;

/// The air's evaporation from a wet pavement, 0.01 mm an hour: Dalton / Penman's wind function, E = 0.26 (1 + 0.54 u)
/// mm/day per hPa of vapour deficit, the deficit ~0.6 hPa per degC of pavement above the dew point (tp, td in
/// 0.01 degC, wind in 0.1 m/s): 10 degC over the dew point in a 2 m/s wind 0.135 mm/h, a humid night (1.5 degC) 0.02,
/// at or under the dew point none (the road stays wet).
pub fn air_evap(tp: i64, td: i64, wind: i64) -> i64 {
    (tp - td).max(0) * (1000 + 54 * wind.max(0)) * 65 / 10_000_000
}

/// Saturation vapour pressure (Pa) over ice and over liquid water, -40 to 0 degC every 2 degC (Murphy and Koop 2005,
/// QJRMS 131, eqs. 7 and 10).
const E_SAT: [(i64, i64); 21] = [
    (13, 19), (16, 23), (20, 28), (25, 35), (31, 42), (38, 51), (47, 61), (57, 74), (70, 88), (85, 105), (103, 126),
    (125, 149), (151, 176), (181, 208), (217, 244), (260, 286), (310, 335), (369, 391), (437, 455), (518, 528),
    (611, 611),
];

/// Saturation vapour pressure (Pa) over liquid water, 0 to 10 degC every 2 degC (Murphy and Koop 2005, eq. 10): a dew
/// point above 0 degC over a pavement still below it (a warm, moist air mass arriving on a cold deck).
const E_WATER_ABOVE_0: [i64; 6] = [611, 706, 813, 935, 1073, 1228];

/// The air's vapour pressure (Pa) at a dew point td (0.01 degC, over water; held to -40..10 degC).
fn e_air(td: i64) -> i64 {
    if td <= 0 {
        return e_sat(td, false).0;
    }
    let t = td.min(1000);
    let i = ((t / 200) as usize).min(E_WATER_ABOVE_0.len() - 2);
    let (a, b) = (E_WATER_ABOVE_0[i], E_WATER_ABOVE_0[i + 1]);
    a + (b - a) * (t - 200 * i as i64) / 200
}

/// The saturation vapour pressure (Pa) at t (0.01 degC, held to -40..0 degC) over ice or water, and its slope over
/// the 2 degC step (Pa per 2 degC).
fn e_sat(t: i64, over_ice: bool) -> (i64, i64) {
    let t = t.clamp(-4000, 0) + 4000;
    let i = ((t / 200) as usize).min(E_SAT.len() - 2);
    let pick = |k: usize| if over_ice { E_SAT[k].0 } else { E_SAT[k].1 };
    let (a, b) = (pick(i), pick(i + 1));
    (a + (b - a) * (t - 200 * i as i64) / 200, b - a)
}

/// Sublimation from frost and a glaze on a pavement below 0 degC, 0.01 mm an hour: Penman's two terms as air_evap's and
/// SUN_EVAP_DIV's evaporation take them, over ice. The air: the same Dalton wind function on the real vapour deficit,
/// ice's saturation pressure at the pavement less the air's (td a dew point, over water; at -3 degC under a -14 degC dew
/// point 2.7 hPa, ~0.25 hPa per degC of the gap where air_evap's would take 0.6), and negative below the frost point (deposition, which offsets the sun's share). The sun:
/// SUN_EVAP_DIV's Delta / (Delta + gamma) of ~0.55 taken at ice's slope, with gamma at sublimation's latent heat
/// (58 Pa/degC: ~0.41 at -3 degC), at the latent heat of vaporisation it was calibrated on over sublimation's
/// (2.45 / 2.83 MJ/kg). Both terms are summed in 0.0001 mm before the one rounding, so neither is truncated alone. The net,
/// never below 0 (frost forms in Road::step's own term).
pub fn ice_sublimation(tp: i64, td: i64, wind: i64, sw: i64) -> i64 {
    if tp >= 0 {
        return 0;
    }
    let (ei, d2) = e_sat(tp, true);
    let ea = e_air(td);
    let air = (ei - ea) * (1000 + 54 * wind.max(0)) * 65 / 60_000;
    let sun = sw.max(0) * d2 * 2_450_000 / ((d2 + 116) * 55 * SUN_EVAP_DIV * 283);
    (air + sun).max(0) / 100
}

/// What salt melts in an hour, or keeps liquid of a freezing rain (0.01 mm).
fn melts(salt: i64, tp: i64) -> i64 {
    if salt > 0 && tp > -900 { (200 * (tp + 900) / 900).min(salt * 2) } else { 0 }
}

/// What an hour's traffic sprays off a water film (0.01 mm).
fn sprayed(water: i64, veh: i64) -> i64 {
    water * veh / (veh + 2000)
}

/// What a film (0.01 mm) loses in an hour to the sun, the air and, over 0.5 mm, the crossfall.
fn dried(h: &Hour, tp: i64, water: i64) -> i64 {
    (h.sw / SUN_EVAP_DIV + air_evap(tp, h.td, h.wind) + if water > 50 { water / 10 } else { 0 }).min(water)
}

/// The water film rain keeps over the texture (0.01 mm) at a rain rate (0.01 mm an hour): Gallaway et al. 1979
/// (FHWA-RD-79-31), WD = 3.38e-3 T^-0.11 L^0.43 I^0.59 S^-0.42 - T in inches, texture T 0.02 in, drainage path L 24 ft
/// (two lanes from the crown), cross slope S 2 % (as aquaplane.lua's filmMm): 2 mm/h 0.09 mm, 5 mm/h 0.52 mm, 10 mm/h
/// 1.04 mm, 25 mm/h 2.14 mm, 50 mm/h 3.48 mm; linear between, flat beyond.
const RAIN_FILM: [(i64, i64); 7] = [(0, 0), (100, 0), (200, 9), (500, 52), (1000, 104), (2500, 214), (5000, 348)];

pub fn rain_film(rain: i64) -> i64 {
    if rain <= 0 {
        return 0;
    }
    for w in RAIN_FILM.windows(2) {
        let ((r0, f0), (r1, f1)) = (w[0], w[1]);
        if rain <= r1 {
            return f0 + (f1 - f0) * (rain - r0) / (r1 - r0);
        }
    }
    RAIN_FILM[RAIN_FILM.len() - 1].1
}

impl Road {
    /// Whether the class is salted here and its last dose is half gone.
    fn wants_salt(&self, regime: i64, class: usize) -> bool {
        salted(regime, class) && self.salt < SALT_DOSE / 2
    }

    /// One hour of a class's road (plan 2.7). treat: snow or ice is forecast for it within 6 h (look_ahead).
    pub fn step(&mut self, h: &Hour, class: usize, bridge: bool, regime: i64, treat: bool) {
        let veh = AADT[class] * DAY_CURVE[h.hour as usize] / 1000;
        let tp = pavement(h, veh, bridge);
        let (mut loose, mut edge, mut packed) = (self.loose as i64, self.edge as i64, self.packed as i64);
        let (mut ice, mut water, mut salt, mut frost) =
            (self.ice as i64, self.water as i64, self.salt as i64, self.frost as i64);
        let (mut passes, mut polish) = (self.passes as i64, self.polish as i64);
        let mut banks = self.banks as i64;
        let salts = salted(regime, class);
        let brine = |salt: i64| salt > 0 && tp > -900; // salt works above -9 degC [R1]
        // pre-treatment 6 h before forecast snow or a wet road's freeze (#1641), and while it snows [R1]
        if self.wants_salt(regime, class) && (treat || h.snow > 0) && tp > -900 {
            salt = SALT_DOSE as i64;
        }
        // snow: sticks on pavement at or below 0 degC, or on a heavy rate (> 2.5 cm/h) up to +2 degC; else contact
        // melt 1.0 mm per degC an hour into the water film [guess]
        let mut snow = h.snow;
        let heavy = snow * 100 / new_density(h.t, h.wind) > 250;
        let tpe = if heavy { if tp <= 200 { tp.min(0) } else { tp - 200 } } else { tp };
        if tpe > 0 {
            let m = snow.min(tpe);
            snow -= m;
            water += m;
        }
        loose += snow;
        edge += snow;
        if snow >= 100 {
            passes /= 2; // a fresh cover over the tracks
        }
        // rain: freezing rain (glaze) on pavement below 0 degC without brine, else the water film
        let mut freezing = 0; // (freezing rain into brine)
        if h.rain > 0 {
            if tp < 0 && !brine(salt) {
                ice += h.rain;
            } else {
                if tp < 0 {
                    freezing = h.rain;
                }
                water += h.rain;
                salt -= (h.rain / 4).min(salt); // diluted
            }
        }
        // salt melts up to 2 mm an hour, less as it gets colder: (T + 9) / 9 [R1 limit; the rate is the plan's]; it keeps
        // that much freezing rain liquid first, and an ice storm's rest glazes the road all the same
        let mut cap = melts(salt, tp);
        let glaze = (freezing - cap).max(0);
        water -= glaze;
        ice += glaze;
        cap -= freezing - glaze;
        if brine(salt) {
            let used0 = cap;
            for v in [&mut loose, &mut packed, &mut ice, &mut frost] {
                let m = (*v).min(cap);
                *v -= m;
                cap -= m;
                water += m;
            }
            let used = used0 - cap;
            let e = edge.min(used0 / 2);
            edge -= e;
            water += e;
            salt -= (used + e) / 2;
        }
        if water > 50 {
            salt -= salt / 50; // runoff carries it off
        }
        // traffic: churns loose snow out of the tracks where brine works or near 0 degC (half to water, half to the
        // edge: wet-black tracks within 1-3 h on busy salted roads [R1]); compacts it below -1 degC unsalted;
        // polishes packed snow toward ice between -6 and 0 degC; wears frost; sprays water off
        if veh > 0 {
            passes += veh;
            if loose > 0 {
                if brine(salt) || tp > -100 {
                    let moved = loose * veh / (veh + 600);
                    loose -= moved;
                    water += moved / 2;
                    edge += moved - moved / 2;
                } else {
                    let c = loose * veh / (veh + 300);
                    loose -= c;
                    packed += c;
                }
            }
            if packed > 0 && (-600..=0).contains(&tp) {
                polish += veh;
            }
            frost -= frost * veh / (veh + 200);
            water -= sprayed(water, veh);
        }
        // plow: once the loose depth reaches the trigger (5 cm in M1-M2, 3 cm in M3-M4), one pass per cycle: 90 % of
        // it to the banks, 0.5 cm left; salted classes get a dose, the packed-snow regimes grit [R1; the pass is
        // the plan's guess]
        let mut since_plow = self.since_plow as i64 + 1;
        let mut grit = (self.grit as i64 - 1).max(0);
        let trigger = if regime <= 2 { 500 } else { 300 };
        // (the trigger counts packed snow too: traffic packs a fall on a busy cold road before it lies 3 cm loose)
        if plowed(regime, class) && loose + packed / 4 >= trigger && since_plow >= CYCLE_H[class] as i64 {
            let keep = loose.min((loose / 10).max(50));
            banks += loose - keep + edge * 9 / 10;
            loose = keep;
            edge /= 10;
            since_plow = 0;
            if salts {
                banks += packed / 2;
                packed /= 2; // the blade scrapes packed snow where the policy is bare pavement
                if tp > -900 {
                    salt = salt.max(SALT_DOSE as i64);
                }
            } else {
                // the packed-snow policy: scraped down to 3 cm (1200 at 400 kg/m3), gritted where the regime grits
                banks += (packed - 1200).max(0);
                packed = packed.min(1200);
                if regime >= 3 {
                    grit = GRIT_H as i64;
                }
            }
        }
        // melt above 0 degC: contact 1 mm per degC an hour, plus the sun on a 0.5 albedo cover; snow first, then the
        // films
        if tp > 0 {
            let mut m = tp;
            let mut sun = h.sw * 54 / 100;
            for v in [&mut loose, &mut packed, &mut edge] {
                let x = (*v).min(m + sun);
                let from_sun = x.min(sun);
                sun -= from_sun;
                m -= x - from_sun;
                *v -= x;
                water += x;
            }
            for v in [&mut ice, &mut frost] {
                let x = (*v).min(m);
                m -= x;
                *v -= x;
                water += x;
            }
        }
        // the water film: what the pavement holds after the hour's drainage (the sheet flow runs off a 2 % crossfall
        // within minutes: the texture's water, plus the film the rain still keeps on the road), then evaporates (sun,
        // the air's dryness and the wind); freezes into black ice below 0 degC without brine. (Without the cap a 2 mm/h
        // rain stood 20 mm deep and a sunny residential street stayed wet 10 h after a shower, then froze as thick
        // ice; the old 0.02 mm/h floor dried a road under a humid night that stays wet: grip pass 2, 2026-11-27.)
        water = water.min(FILM_HOLD + rain_film(h.rain));
        let dried = dried(h, tp, water);
        water -= dried;
        if tp < 0 && water > 0 && !brine(salt) {
            ice += water;
            water = 0;
        }
        // sublimation below 0 degC by day (#1641): the sun and the dry air take frost and a glaze as they take a water
        // film (ice_sublimation), frost first, less what this hour's evaporation already took from the film. Only in
        // daylight (pavement()'s day): a night's refrozen film stays black ice till the morning. Only on a bare surface
        // (out()'s snow depth under 1 mm) and while nothing falls: a glaze under a cover keeps, and freezing rain or drizzle
        // glazes the deck as it falls (freezing_rain_glazes). Without it ice left a
        // deck only above 0 degC, so in a dry, sunny cold spell an overpass stayed iced for days after one freezing
        // night.
        if tp < 0 && h.sw > 20 && h.snow + h.rain == 0 && loose + packed / 4 < 10 {
            let mut sub = (ice_sublimation(tp, h.td, h.wind, h.sw) - dried).max(0);
            for v in [&mut frost, &mut ice] {
                let x = (*v).min(sub);
                *v -= x;
                sub -= x;
            }
        }
        // frost: pavement below 0 degC and below the dew point, calm (< 3 m/s), no precipitation [R1]; on brine the
        // vapour goes into the film instead, diluting it as rain does (#1641)
        if h.snow + h.rain == 0 && tp < 0 && tp < h.td && h.wind < 30 {
            let dew = ((h.td - tp) / 100 + 1).min(5);
            if brine(salt) {
                water += dew;
                salt -= (dew / 4).min(salt);
            } else {
                frost += dew;
            }
        }
        if loose + packed == 0 {
            polish = 0;
        }
        banks -= (if h.t > 0 { h.t / 5 } else { 0 }).min(banks); // banks melt slowly (surface over volume)
        *self = Road {
            loose: loose.max(0) as i32,
            edge: edge.max(0) as i32,
            packed: packed.max(0) as i32,
            ice: ice.max(0) as i32,
            water: water.max(0) as i32,
            salt: salt.max(0) as i32,
            frost: frost.max(0) as i32,
            passes: passes.min(1_000_000) as i32,
            polish: polish.min(1_000_000) as i32,
            since_plow: since_plow.min(1_000_000) as i32,
            grit: grit as i32,
            banks: banks.max(0) as i32,
        };
    }

    /// The lanes' condition, its depth (0.1 mm) and the edge's (plan 2.7 output) at pavement temperature tp.
    pub fn out(&self, tp: i64) -> RoadOut {
        let (loose, packed, ice, water) = (self.loose as i64, self.packed as i64, self.ice as i64, self.water as i64);
        let brine = self.salt > 0 && tp > -900;
        let wet = water > 0 || tp > -50 || brine;
        let packed_d = packed / 4;
        let snow_d = loose + packed_d;
        // (a damp road's film frozen, 0.05 mm, is black ice already: a glaze that thin is as slippery; at the old 0.2 mm
        // a damp street freezing at night read dry once the water film was held to what a pavement keeps)
        let cond = if ice >= 50 && snow_d < 30 || ice >= BLACK_ICE_MIN && snow_d < 10 {
            if tp >= -50 && water >= 10 {
                WET_ICE
            } else if ice >= 150 {
                ICE
            } else {
                BLACK_ICE
            }
        } else if snow_d >= 10 {
            if packed >= 40 && (packed_d >= loose || loose < 100) {
                if self.polish >= 2000 { PACKED_ICY } else { PACKED }
            } else if loose < 100 {
                if wet { if brine { SALT_WET } else { WET } } else { DUSTING }
            } else if wet {
                SLUSH
            } else {
                LOOSE
            }
        } else if self.frost as i64 >= FROST_MIN && tp < 0 {
            FROST
        } else if water >= 20 {
            if brine { SALT_WET } else { WET }
        } else if water >= 3 {
            DAMP
        } else {
            DRY
        };
        let edge = self.edge as i64;
        let edge_cond = if edge < 10 {
            if water >= 20 { WET } else { DRY }
        } else if edge < 100 {
            DUSTING
        } else if wet {
            SLUSH
        } else {
            LOOSE
        };
        // slush lies at ~300 kg/m3: a third of the loose depth
        let depth = if cond == SLUSH { loose / 3 } else { snow_d };
        RoadOut {
            cond,
            depth,
            tp,
            edge_cond,
            edge_depth: if edge_cond == SLUSH { edge / 3 } else { edge },
            grit: self.grit > 0,
            track: track(self.passes as i64),
            banks: self.banks as i64,
        }
    }
}

/// The ground outputs of a site: depth (0.1 mm), SWE, density, held water, albedo permille, age h, crust, wet, the
/// depth bin (hysteresis from prev_bin), cover 0..8, air and surface temperatures (0.01 degC).
pub const GROUND_OUT: usize = 12;

pub(crate) fn ground_out(g: &Ground, h: &Hour, prev_bin: i64) -> [i64; GROUND_OUT] {
    let d = g.depth();
    [d, g.swe as i64, g.rho as i64, g.liquid as i64, g.albedo as i64 / 100, g.age as i64, g.crust as i64,
     g.wet() as i64, depth_bin(d, prev_bin), cover(d), h.t, h.tsurf]
}

/// Records [n x NF] as rows.
pub fn rows(f: &[i32]) -> Vec<&[i32]> {
    f.as_chunks::<NF>().0.iter().map(|r| r.as_slice()).collect()
}

/// The ground pack of a site through the records up to `upto` (inclusive), seeded from the first record's depth.
pub fn run_ground(recs: &[&[i32]], upto: usize, s: &Site) -> (Ground, Hour) {
    let first = recs.first().map(|r| field(r, F_DEPTH, 0)).unwrap_or(0);
    let mut g = Ground::seed(first, s.z as i64 - s.z_cell as i64);
    let mut last = Hour::default();
    for r in recs.iter().take(upto + 1) {
        let h = downscale(r, s);
        g.step(&h, s.forest, radiation_index(s.aspect, s.lat_e2, h.month));
        last = h;
    }
    (g, last)
}

/// Forecast hours used for road pre-treatment.
pub const SNOW_LOOKAHEAD: usize = 6;

/// Which roads (P0..P4, then their decks) a crew salts this hour by the forecast (Road::step's treat): snow within
/// SNOW_LOOKAHEAD hours, or the road's own pavement below 0 degC within them (this hour included) while it is wet:
/// the film it holds, less what the traffic sprays off and what dries on the way, rain, or frost, less what the traffic
/// wears off, as Road::step has them (#1641: a wet deck before a plain overnight freeze got no salt and iced). Without
/// brine, freezing rain is ice as it falls, and so is what is left of a film after its hour: they count with the glaze
/// already there, and new frost with the frost already there; those alone are no reason (a dry night). Per road, as a deck
/// freezes hours before the road beside it. h: the current hour, next: the hours after it (read only while a road wants
/// salt).
pub fn look_ahead(h: &Hour, next: impl Iterator<Item = Hour>, regime: i64, roads: &[Road; 2 * CLASSES])
                  -> [bool; 2 * CLASSES] {
    let mut due = [false; 2 * CLASSES];
    let mut open: [bool; 2 * CLASSES] = std::array::from_fn(|k| roads[k].wants_salt(regime, k % CLASSES));
    let mut film = roads.map(|r| r.water as i64);
    let mut ice = roads.map(|r| r.ice as i64);
    let mut frost = roads.map(|r| r.frost as i64);
    let mut hours = std::iter::once(*h).chain(next.take(SNOW_LOOKAHEAD));
    while open.contains(&true) {
        let Some(f) = hours.next() else { break };
        if f.snow > 0 {
            return [true; 2 * CLASSES];
        }
        for k in 0..2 * CLASSES {
            if !open[k] {
                continue;
            }
            let veh = AADT[k % CLASSES] * DAY_CURVE[f.hour as usize] / 1000;
            let tp = pavement(&f, veh, k >= CLASSES);
            let salt = roads[k].salt as i64;
            let freezes = tp < 0 && !(salt > 0 && tp > -900);
            frost[k] -= frost[k] * veh / (veh + 200);
            // (freezing rain is ice but for what the salt left there, diluted by it, keeps liquid: a trace of it nothing)
            let liquid = if tp < 0 { f.rain.min(melts(salt - (f.rain / 4).min(salt), tp)) } else { f.rain };
            ice[k] += f.rain - liquid;
            film[k] += liquid;
            film[k] -= sprayed(film[k], veh);
            let melt = ice[k].min(tp.max(0));
            ice[k] -= melt;
            let hoar = frost[k].min(tp.max(0) - melt);
            frost[k] -= hoar;
            film[k] = (film[k] + melt + hoar).min(FILM_HOLD + rain_film(f.rain));
            let wet = film[k] > 0 || f.rain > 0;
            if tp < 0 {
                let dew = if f.rain == 0 && tp < f.td && f.wind < 30 { ((f.td - tp) / 100 + 1).min(5) } else { 0 };
                frost[k] += dew;
                if wet && ice[k] + film[k] >= BLACK_ICE_MIN || dew > 0 && frost[k] >= FROST_MIN {
                    due[k] = true;
                    open[k] = false;
                }
            }
            if film[k] > 0 {
                film[k] -= dried(&f, tp, film[k]);
                if freezes {
                    ice[k] += std::mem::take(&mut film[k]);
                }
            }
        }
    }
    due
}

/// The deepest lying snow a replay's roads start under, mm at the road: permanent snow or a bad value is no 10 m on one.
const ROAD_SEED_MAX: i64 = 1000;

/// start_roads' second half (called by nothing else).
/// The roads (P0..P4, then their decks) at a window's start, from the snow lying there (depth mm, and dz m to the site,
/// as Ground::seed takes them): on the classes nobody salts it lies as it fell, at the loose snow's 100 kg/m3, less
/// what a day's traffic packs by Road::step's rule (all of it on a busy road, little on a track), and at the edge; where
/// they are plowed, one pass of Road::step's own plow has been (over its trigger: 3 cm packed at most, a tenth at the edge).
/// Without it a road under snow older than the window read bare. A trace (1 cm) is no cover, and from there the
/// seed fades in to the whole depth at 2 cm. Salted classes start clean.
fn seed_roads(depth_mm: i64, dz: i64, regime: i64) -> [Road; 2 * CLASSES] {
    let lying = (Ground::seed_swe(depth_mm, dz) * 100 / 250).min(10 * ROAD_SEED_MAX);
    let lying = lying.min(2 * (lying - 100)); // (0.1 mm)
    std::array::from_fn(|k| {
        let (mut r, class) = (Road::default(), k % CLASSES);
        if lying > 0 && !salted(regime, class) {
            let mut loose = lying;
            for share in DAY_CURVE {
                let veh = AADT[class] * share / 1000;
                loose -= loose * veh / (veh + 300);
                r.passes += veh as i32;
            }
            (r.loose, r.packed, r.edge) = (loose as i32, (lying - loose) as i32, lying as i32);
            if plowed(regime, class) {
                // (a dry, windy midnight hour at -10 degC: nothing else of the step acts; the banks are the fall's, not kept)
                let cold = Hour { t: -1000, td: -1000, tsurf: -1000, wind: 30, month: 1, ..Hour::default() };
                r.since_plow = CYCLE_H[class];
                r.step(&cold, class, false, regime, false);
                (r.since_plow, r.banks) = (0, 0);
            }
        }
        r
    })
}

/// Lying snow at the end of a replay's first hour: mm deep at the height z (m), wherever that depth was read.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Lying {
    pub mm: i64,
    pub z: i64,
}

impl Lying {
    /// The first record's own depth: the model's, at the forcing cell's height.
    pub fn of_record(first: &[i32], s: &Site) -> Lying {
        Lying { mm: field(first, F_DEPTH, 0), z: s.z_cell as i64 }
    }
}

/// The roads any replay starts with at a site (run_roads, roadstate.rs, the pack's cold start: snowpack::cold_roads), the
/// whole rule in its order: the lying snow at the height it was read at; less the first hour's own fall at that same height
/// (a depth is the one at the hour's end, that fall in it at the new snow's density, and the replay lays it on the roads
/// itself); what is left moved to the site's height, capped, and laid by regime and class (seed_roads). The fall taken off
/// at another height than the depth's left other old snow in the pack than live (Codex's fourth review).
pub fn start_roads(lying: Lying, first: &[i32], s: &Site, regime: i64) -> [Road; 2 * CLASSES] {
    let h = downscale(first, &Site { z: lying.z as i32, built: 0, ..*s });
    let before = (lying.mm - h.snow * 10 / new_density(h.t, h.wind)).max(0);
    seed_roads(before, s.z as i64 - lying.z, regime)
}

/// The road classes P0..P4, then their bridge variants, through the records up to `upto` (inclusive) from the first
/// record's lying snow (start_roads; roads keep under 10 days of memory otherwise: the window replays them, plan 2.10).
pub fn run_roads(recs: &[&[i32]], upto: usize, s: &Site, regime: i64) -> [RoadOut; 2 * CLASSES] {
    roads_through(recs, upto, s, regime).0
}

/// Downscale each record once. The current hour and six possible future
/// hours fit on the stack, even for a ten-day winter replay. Keep the
/// future records after the requested hour for road pre-treatment.
pub(crate) fn roads_through<R: AsRef<[i32]>>(
    recs: &[R], upto: usize, s: &Site, regime: i64,
) -> ([RoadOut; 2 * CLASSES], Hour) {
    const WIDTH: usize = SNOW_LOOKAHEAD + 1;
    let mut roads = recs.first().map(|r| {
        let r = r.as_ref();
        start_roads(Lying::of_record(r, s), r, s, regime)
    }).unwrap_or_default();
    let mut last = Hour::default();
    let mut window = [Hour::default(); WIDTH];
    for (dst, row) in window.iter_mut().zip(recs) {
        *dst = downscale(row.as_ref(), s);
    }
    let count = recs.len().min(upto.saturating_add(1));
    for i in 0..count {
        let slot = i % WIDTH;
        let h = window[slot];
        let next = (i + 1..recs.len().min(i + WIDTH)).map(|j| window[j % WIDTH]);
        let treat = look_ahead(&h, next, regime, &roads);
        for (k, road) in roads.iter_mut().enumerate() {
            road.step(&h, k % CLASSES, k >= CLASSES, regime, treat[k]);
        }
        last = h;
        if i + 1 < count {
            if let Some(next) = recs.get(i + WIDTH) {
                window[slot] = downscale(next.as_ref(), s);
            }
        }
    }
    let mut out = [RoadOut::default(); 2 * CLASSES];
    for (k, road) in roads.iter().enumerate() {
        let veh = AADT[k % CLASSES] * DAY_CURVE[last.hour as usize] / 1000;
        out[k] = road.out(pavement(&last, veh, k >= CLASSES));
    }
    (out, last)
}

/// The pack's band table of a cell: for each of BAND_DZ, the open ground's depth (0.1 mm) facing the pole and facing
/// the equator, and the forest floor's (flat).
pub fn run_bands(recs: &[&[i32]], upto: usize, z_cell: i32, lat_e2: i32) -> [[i64; 4]; 8] {
    let mut out = [[0i64; 4]; 8];
    for (b, dz) in BAND_DZ.iter().enumerate() {
        let base = Site { z: z_cell + dz, z_cell, lat_e2, built: 0, forest: false, aspect: -1 };
        let (pole, eq) = (run_ground(recs, upto, &base).0, run_ground(recs, upto, &Site { aspect: 1, ..base }).0);
        out[b][0] = pole.depth();
        out[b][1] = eq.depth();
        out[b][2] = run_ground(recs, upto, &Site { forest: true, aspect: 0, ..base }).0.depth();
        out[b][3] = pole.age.min(eq.age) as i64;
    }
    out
}

/// Cover 0..8 of a depth bin (the band table's, W2's look: a dusting half white, light cover nearly full).
pub const COVER_OF_BIN: [i64; 7] = [0, 4, 7, 8, 8, 8, 8];

/// Age class 0..3 of hours since the last snowfall: fresh (under a day), settled (3 days), old (10 days), dirty.
pub fn age_class(age_h: i64) -> i64 {
    if age_h < 24 {
        0
    } else if age_h < 72 {
        1
    } else if age_h < 240 {
        2
    } else {
        3
    }
}

/// W2's band table (snowcover.Table rows) from run_bands: per band (z m, cover 0..8, depth bin 0..6, age 0..3) of the
/// flat ground (the mean of both aspects: W2 moves the line by aspect itself); the bins with 15 % hysteresis from
/// prev_bins (-1: none). Only a bin or an age class moving changes a row, so the texture keys change only then.
pub fn band_table(bands: &[[i64; 4]; 8], z_cell: i32, prev_bins: &[i64]) -> [[i64; 4]; 8] {
    let mut out = [[0i64; 4]; 8];
    for b in 0..8 {
        let d = (bands[b][0] + bands[b][1]) / 2;
        let bin = depth_bin(d, prev_bins.get(b).copied().unwrap_or(-1));
        let age = if bin == 0 { 0 } else { age_class(bands[b][3]) };
        out[b] = [(z_cell + BAND_DZ[b]) as i64, COVER_OF_BIN[bin as usize], bin, age];
    }
    out
}

/// How far above the highest real ground of its cell (our DEM) a band table reaches, m: a little over what a DEM
/// sample grid misses of a summit (relief_top).
pub const RELIEF_MARGIN_M: i64 = 200;

/// W2's band table (band_table) cut to the cell's real relief, ground_max m the highest ground of the cell (our DEM).
/// The kernel's bands are the cell's forcing carried up a lapse rate to +1,500 m: above the cell's own ground they are
/// extrapolated, never observed, and the photos hold the top row past it for every higher mountain in view (London's
/// top band, 1,512 m, said 7/D2 on 2026-11-27, over a cell whose ground stays below a few hundred metres). Here no row lies above
/// top = ground_max + RELIEF_MARGIN_M: the first band past it is replaced by a row AT top (the two bands round it
/// blended as band_depth does, its depth bin with that band's hysteresis), the bands above go. The rows below the
/// cell's ground stay (held downwards they give the lower bands' state, never more snow). Returns the rows (1..8,
/// lowest first) and the depth bins of all 8 bands (the next call's prev_bins). Integers only.
pub fn band_table_relief(bands: &[[i64; 4]; 8], z_cell: i32, prev_bins: &[i64], ground_max: i64)
                         -> (Vec<[i64; 4]>, [i64; 8]) {
    let full = band_table(bands, z_cell, prev_bins);
    let mut bins = full.map(|r| r[2]);
    let top = ground_max + RELIEF_MARGIN_M;
    let mut rows = Vec::with_capacity(8);
    for b in 0..8 {
        let z = z_cell as i64 + BAND_DZ[b] as i64;
        if z <= top {
            rows.push(full[b]);
            continue;
        }
        if b == 0 {
            // (the whole table above the cell's ground: the lowest band, which the photos hold everywhere anyway)
            rows.push([top, full[0][1], full[0][2], full[0][3]]);
        } else if rows[b - 1][0] < top {
            let d = band_depth(bands, top - z_cell as i64, 0);
            let bin = depth_bin(d, prev_bins.get(b).copied().unwrap_or(-1));
            let src = if full[b - 1][2] > 0 { b - 1 } else { b };
            let age = if bin == 0 { 0 } else { age_class(bands[src][3]) };
            rows.push([top, COVER_OF_BIN[bin as usize], bin, age]);
            bins[b] = bin;
        } // (else a band lies exactly at the top: it is the last row)
        break;
    }
    (rows, bins)
}

/// The share (eighths) of the ground's snow cover a road in this condition keeps (W2's Table.road per plow class).
pub fn road_share(cond: u8) -> i64 {
    match cond {
        LOOSE => 8,
        PACKED => 6,
        DUSTING | PACKED_ICY => 5,
        SLUSH => 3,
        _ => 0,
    }
}

/// Lake ice (plan 2.9) at a site through the records up to `upto`: freezing degree-days (0.01 degC day: cold hours
/// add, warm hours take away, never below 0), the ice thickness 2.7 sqrt(FDD) cm (x0.7 under more than 10 cm of snow)
/// in mm, and whole days below freezing in a row at the end. The window is 10 days: a lake frozen for weeks reads thin
/// here until the pack (W5) carries the season's degree-days.
pub fn lake_ice(recs: &[&[i32]], upto: usize, s: &Site, snow_depth: i64) -> [i64; 3] {
    let mut fdd: i64 = 0; // 0.01 degC hours
    let mut cold_run: i64 = 0;
    for r in recs.iter().take(upto + 1) {
        let h = downscale(r, s);
        fdd = (fdd - h.t).max(0);
        cold_run = if h.t < 0 { cold_run + 1 } else { 0 };
    }
    let fdd_days = fdd / 24; // 0.01 degC day
    // 2.7 sqrt(FDD degC day) cm = 27 sqrt(fdd_days / 100) mm = 2.7 sqrt(fdd_days) mm
    let mut ice = 27 * isqrt(fdd_days) / 10;
    if snow_depth > 1000 {
        ice = ice * 7 / 10;
    }
    [fdd_days, ice, cold_run / 24]
}

/// Lake ice thickness edges (mm) of W2's frozen-water share: 0 under 2 cm, 2 (a white rim) from 2 cm, 4 from 5 cm, 6
/// from 10 cm, 8 (frozen over, snow on it) from 15 cm [guess on the look; 25 cm is SAFE to drive on, plan 2.9].
pub const LAKE_EDGES: [i64; 4] = [20, 50, 100, 150];

/// W2's Table.ice: the share 0..8 of still water frozen and white, from the ice thickness (mm), changing from `prev`
/// (-1: none) only when the thickness passes an edge by 15 % (its texture keys follow it).
pub fn lake_share(ice_mm: i64, prev: i64) -> i64 {
    let level = |i: i64| LAKE_EDGES.iter().filter(|&&e| i >= e).count() as i64;
    let raw = level(ice_mm);
    if !(0..=4).contains(&(prev / 2)) || prev < 0 {
        return raw * 2;
    }
    let mut l = prev / 2;
    if raw > l {
        while l < 4 && ice_mm * 100 >= LAKE_EDGES[l as usize] * 115 {
            l += 1;
        }
    } else if raw < l {
        while l > 0 && ice_mm * 100 < LAKE_EDGES[(l - 1) as usize] * 85 {
            l -= 1;
        }
    }
    l * 2
}

/// The road condition the weather's wet-road part shows with winter off (BNE_WET_ROADS without BNE_WINTER): the water
/// film only (dry, damp, wet); snow, slush and ice are the winter part's, so a melting or salted cover reads wet and a
/// frozen one damp.
pub fn wet_only(cond: u8) -> u8 {
    match cond {
        DRY | DAMP | WET => cond,
        SALT_WET | SLUSH | WET_ICE | LOOSE | PACKED => WET,
        _ => DAMP,
    }
}

/// Integer square root (floor), exact on every platform.
pub fn isqrt(v: i64) -> i64 {
    if v <= 0 {
        return 0;
    }
    let mut x = v;
    let mut y = (x + 1) / 2;
    while y < x {
        x = y;
        y = (x + v / x) / 2;
    }
    x
}

/// A site's open-ground depth (0.1 mm) read from a band table: the two bands round its elevation blended by integer
/// weights, the aspect's column (flat: the mean of both).
pub fn band_depth(bands: &[[i64; 4]; 8], dz: i64, aspect: i32) -> i64 {
    let col = |b: usize| match aspect {
        a if a < 0 => bands[b][0],
        a if a > 0 => bands[b][1],
        _ => (bands[b][0] + bands[b][1]) / 2,
    };
    if dz <= BAND_DZ[0] as i64 {
        return col(0);
    }
    for b in 0..7 {
        let (lo, hi) = (BAND_DZ[b] as i64, BAND_DZ[b + 1] as i64);
        if dz <= hi {
            return col(b) + (col(b + 1) - col(b)) * (dz - lo) / (hi - lo);
        }
    }
    col(7)
}

/// Everything the snowstate message carries for one site: the ground outputs, the road rows, the band table, lake ice.
pub type StateParts = ([i64; GROUND_OUT], [RoadOut; 2 * CLASSES], [[i64; 4]; 8], [i64; 3]);

pub fn state(f: &[i32], upto: usize, s: &Site, regime: i64, prev_bin: i64) -> StateParts {
    let recs = rows(f);
    if recs.is_empty() {
        let g = Ground::default();
        return (ground_out(&g, &Hour::default(), prev_bin), [RoadOut::default(); 2 * CLASSES], [[0; 4]; 8], [0; 3]);
    }
    let upto = upto.min(recs.len() - 1);
    let (g, h) = run_ground(&recs, upto, s);
    let lake = lake_ice(&recs, upto, s, g.depth());
    (ground_out(&g, &h, prev_bin), run_roads(&recs, upto, s, regime), run_bands(&recs, upto, s.z_cell, s.lat_e2), lake)
}

/// The presets (plan 2.11: a preset is a fixed synthetic forcing record, deterministic by construction): records,
/// the regime they run with, the cell's elevation and latitude x 100. `light`: two cold dry days, then 6 h of light
/// snow (~3 cm) at -3 degC in an M2 climate. `ice`: a cold day, a rainy thaw, a clear frozen night (black ice) and
/// freezing drizzle (glaze) in an M0 climate (no fleet: an ice storm where nobody salts).
pub fn preset(name: &str) -> Option<(Vec<i32>, i64, i32, i32)> {
    // (hours, t, td, precip / h, snow share permille, wind, cloud, tsurf offset)
    type Period = (usize, i32, i32, i32, i32, i32, i32, i32);
    let plan: &[Period] = match name {
        "light" => &[(48, -400, -700, 0, 0, 30, 60, -100), (6, -300, -400, 50, 1000, 30, 100, -100),
                     (12, -400, -600, 0, 0, 20, 90, -100)],
        // (W3's look: two cold days, a 14 h storm of ~28 cm at -5 degC, a cold dry day and a half after it in an M3
        // climate: main roads salted bare, banks along the plowed ones, side streets packed with wheel tracks)
        "heavy" => &[(48, -600, -900, 0, 0, 30, 60, -100), (14, -500, -600, 200, 1000, 40, 100, -100),
                     (30, -700, -1000, 0, 0, 20, 50, -150)],
        "ice" => &[(24, -600, -900, 0, 0, 20, 40, -100), (6, 200, 150, 100, 0, 30, 100, 100),
                   (8, -500, -600, 0, 0, 10, 0, -300), (4, -200, -250, 30, 0, 20, 100, -200),
                   (6, -400, -500, 0, 0, 10, 80, -300)],
        _ => return None,
    };
    let mut out = Vec::new();
    let mut hour = 0i32;
    for &(n, t, td, p, share, wind, cloud, toff) in plan {
        for _ in 0..n {
            let local = hour % 24;
            let day = (8..16).contains(&local);
            let mut r = [MISSING; NF];
            r[F_T2M] = t;
            r[F_TD] = td;
            r[F_PRECIP] = p;
            r[F_SNOWWE] = p * share / 1000;
            r[F_WIND] = wind;
            r[F_SW] = if day { 150 * (100 - cloud) / 100 + 20 } else { 0 };
            r[F_TSURF] = t + toff;
            r[F_ZFREEZE] = if t > 0 { 600 } else { 0 };
            r[F_DEPTH] = 0;
            r[F_RH] = 85;
            r[F_HOUR] = local;
            r[F_MONTH] = 1;
            r[F_CLOUD] = cloud;
            out.extend_from_slice(&r);
            hour += 1;
        }
    }
    let regime = match name { "ice" => 0, "heavy" => 3, _ => 2 };
    Some((out, regime, 200, 4500))
}

/// FNV-1a 64 over a stream of integers (little-endian i64).
pub struct Fnv(pub u64);

impl Fnv {
    pub fn new() -> Fnv {
        Fnv(0xcbf2_9ce4_8422_2325)
    }
    pub fn add(&mut self, v: i64) {
        for b in v.to_le_bytes() {
            self.0 ^= b as u64;
            self.0 = self.0.wrapping_mul(0x0000_0100_0000_01b3);
        }
    }
}

impl Default for Fnv {
    fn default() -> Self {
        Fnv::new()
    }
}

fn splitmix(x: &mut u64) -> u64 {
    *x = x.wrapping_add(0x9e37_79b9_7f4a_7c15);
    let mut z = *x;
    z = (z ^ (z >> 30)).wrapping_mul(0xbf58_476d_1ce4_e5b9);
    z = (z ^ (z >> 27)).wrapping_mul(0x94d0_49bb_1331_11eb);
    z ^ (z >> 31)
}

/// n random forcing records from a seed (splitmix64; plausible winter ranges, a share of MISSING fields).
pub fn random_records(seed: u64, n: usize) -> Vec<i32> {
    let mut x = seed;
    let mut r = |lo: i64, hi: i64| lo + (splitmix(&mut x) % ((hi - lo + 1) as u64)) as i64;
    let mut out = Vec::with_capacity(n * NF);
    for i in 0..n {
        let t = r(-3000, 1500);
        let mut rec = [0i32; NF];
        rec[F_T2M] = t as i32;
        rec[F_TD] = (t - r(0, 1200)) as i32;
        rec[F_TW] = if r(0, 9) == 0 { MISSING } else { (t - r(0, 400)) as i32 };
        let p = if r(0, 2) == 0 { r(0, 800) } else { 0 };
        rec[F_PRECIP] = p as i32;
        rec[F_SNOWWE] = if r(0, 4) == 0 { MISSING } else { (p * r(0, 1000) / 1000) as i32 };
        rec[F_WIND] = r(0, 250) as i32;
        rec[F_SW] = r(0, 800) as i32;
        rec[F_TSURF] = if r(0, 9) == 0 { MISSING } else { (t + r(-500, 500)) as i32 };
        rec[F_ZFREEZE] = if r(0, 3) == 0 { MISSING } else { r(-200, 4000) as i32 };
        rec[F_DEPTH] = r(0, 900) as i32;
        rec[F_RH] = r(20, 100) as i32;
        rec[F_HOUR] = (i % 24) as i32;
        rec[F_MONTH] = r(1, 12) as i32;
        rec[F_CLOUD] = r(0, 100) as i32;
        out.extend_from_slice(&rec);
    }
    out
}

/// The determinism check: n random records stepped as one series through the ground pack (open and forest, three
/// aspects, five elevations) and every road class (each regime, plain and bridge), every hour's state hashed. The
/// same number on every platform (tools/snow_selftest, server/tests/test_snow.py's golden value).
pub fn selftest(seed: u64, n: usize) -> u64 {
    let f = random_records(seed, n);
    let recs = rows(&f);
    let mut hash = Fnv::new();
    let mut sites = Vec::new();
    for (zi, z) in [-400, 0, 300, 900, 2000].iter().enumerate() {
        for aspect in -1..=1 {
            for forest in [false, true] {
                sites.push(Site { z: 500 + z, z_cell: 500, lat_e2: [-6500, 4000, 4700, 6000, 1000][zi], built: 100 * zi as i32,
                                  forest, aspect });
            }
        }
    }
    let mut grounds: Vec<Ground> = sites.iter().map(|s| Ground::seed(field(recs[0], F_DEPTH, 0), s.z as i64 - 500))
                                        .collect();
    let road_site = Site { z: 520, z_cell: 500, lat_e2: 4500, built: 300, forest: false, aspect: 0 };
    let lying = Lying::of_record(recs[0], &road_site);
    let mut roads: [_; 5] = std::array::from_fn(|regime| start_roads(lying, recs[0], &road_site, regime as i64));
    let mut bins = vec![-1i64; sites.len()];
    for (i, r) in recs.iter().enumerate() {
        for (k, s) in sites.iter().enumerate() {
            let h = downscale(r, s);
            grounds[k].step(&h, s.forest, radiation_index(s.aspect, s.lat_e2, h.month));
            let o = ground_out(&grounds[k], &h, bins[k]);
            bins[k] = o[8];
            for v in o {
                hash.add(v);
            }
        }
        let h = downscale(r, &road_site);
        for (regime, rs) in roads.iter_mut().enumerate() {
            let treat = look_ahead(&h, recs[i + 1..].iter().map(|r| downscale(r, &road_site)), regime as i64, rs);
            for (k, road) in rs.iter_mut().enumerate() {
                road.step(&h, k % CLASSES, k >= CLASSES, regime as i64, treat[k]);
                let veh = AADT[k % CLASSES] * DAY_CURVE[h.hour as usize] / 1000;
                let o = road.out(pavement(&h, veh, k >= CLASSES));
                for v in [o.cond as i64, o.depth, o.tp, o.edge_cond as i64, o.edge_depth, o.grit as i64, o.track,
                          o.banks, road.loose as i64, road.packed as i64, road.ice as i64, road.water as i64,
                          road.salt as i64, road.frost as i64, road.polish as i64] {
                    hash.add(v);
                }
            }
        }
    }
    for s in sites.iter().step_by(5) {
        for v in lake_ice(&recs, recs.len() - 1, s, 0) {
            hash.add(v);
        }
    }
    hash.0
}

#[cfg(not(snow_standalone))]
pub mod py {
    //! The server's calls (server/snow.py).
    use super::*;
    use numpy::{IntoPyArray, PyArray2, PyReadonlyArray2};
    use pyo3::exceptions::PyValueError;
    use pyo3::prelude::*;

    type StateOut = (Vec<i64>, Vec<Vec<i64>>, Vec<Vec<i64>>, Vec<i64>);

    /// The snow state of a site: forcing [n x NF] int32 (snow.rs F_* layout, MISSING = -2^31), the current hour's row
    /// `upto`, the site (elevation m, the forcing cell's elevation m, latitude x 100, built-up permille, aspect -1/0/1,
    /// forest), the plow regime 0..4 and the previous depth bin (-1: none). Returns (ground outputs (GROUND_OUT),
    /// road rows P0..P4 then bridges [cond, depth 0.1 mm, pavement 0.01 degC, edge cond, edge depth, grit, track
    /// permille, banks 0.01 mm], band rows [z m, depth facing the pole, facing the equator, forest floor (0.1 mm)]).
    #[pyfunction]
    #[allow(clippy::too_many_arguments)]
    pub fn snow_state(forcing: PyReadonlyArray2<'_, i32>, upto: usize, z_site: i32, z_cell: i32, lat_e2: i32,
                      built: i32, aspect: i32, forest: bool, regime: i64, prev_bin: i64) -> PyResult<StateOut> {
        let a = forcing.as_array();
        if a.ncols() != NF {
            return Err(PyValueError::new_err(format!("snow_state: forcing needs {NF} columns, has {}", a.ncols())));
        }
        let f: Vec<i32> = a.iter().copied().collect();
        let site = Site { z: z_site, z_cell, lat_e2, built: built.clamp(0, 1000), forest, aspect: aspect.signum() };
        let (g, roads, bands, lake) = state(&f, upto, &site, regime.clamp(0, 4), prev_bin);
        let roads = roads.iter().map(|o| vec![o.cond as i64, o.depth, o.tp, o.edge_cond as i64, o.edge_depth,
                                              o.grit as i64, o.track, o.banks]).collect();
        let bands = bands.iter().enumerate()
                         .map(|(b, r)| vec![(z_cell + BAND_DZ[b]) as i64, r[0], r[1], r[2], r[3]]).collect();
        Ok((g.to_vec(), roads, bands, lake.to_vec()))
    }

    /// A preset's synthetic forcing: (records [n x NF] int32, regime, cell elevation m, latitude x 100), or None.
    #[pyfunction]
    pub fn snow_preset<'py>(py: Python<'py>, name: &str)
                            -> Option<(Bound<'py, PyArray2<i32>>, i64, i32, i32)> {
        let (f, regime, z, lat) = preset(name)?;
        let n = f.len() / NF;
        let arr = numpy::ndarray::Array2::from_shape_vec((n, NF), f).ok()?.into_pyarray(py);
        Some((arr, regime, z, lat))
    }

    /// A site's open-ground depth (0.1 mm) from snow_state's band rows (as returned: [z, pole, equator, forest]),
    /// at dz m from the cell's elevation and aspect -1/0/1.
    #[pyfunction]
    pub fn snow_band_depth(bands: Vec<Vec<i64>>, dz: i64, aspect: i32) -> PyResult<i64> {
        Ok(band_depth(&band_rows(&bands)?, dz, aspect.signum()))
    }

    fn band_rows(bands: &[Vec<i64>]) -> PyResult<[[i64; 4]; 8]> {
        if bands.len() != 8 || bands.iter().any(|r| r.len() != 5) {
            return Err(PyValueError::new_err("snow bands: 8 rows of 5 [z, pole, equator, forest, age h]"));
        }
        let mut t = [[0i64; 4]; 8];
        for (b, r) in bands.iter().enumerate() {
            t[b] = [r[1], r[2], r[3], r[4]];
        }
        Ok(t)
    }

    /// W2's band table from snow_state's band rows (snowcover.Table rows: [z m, cover 0..8, depth bin 0..6, age
    /// 0..3] lowest first) with the bins' hysteresis from prev_bins (8 values, -1: none), and the road shares
    /// (eighths of the ground's cover kept) of the given road condition codes (P0..P4).
    #[pyfunction]
    pub fn snow_band_table(bands: Vec<Vec<i64>>, prev_bins: Vec<i64>, road_conds: Vec<u8>)
                           -> PyResult<(Vec<Vec<i64>>, Vec<i64>)> {
        let t = band_rows(&bands)?;
        let z_cell = (bands[2][0] - BAND_DZ[2] as i64) as i32;
        let rows = band_table(&t, z_cell, &prev_bins).iter().map(|r| r.to_vec()).collect();
        Ok((rows, road_conds.iter().map(|&c| road_share(c)).collect()))
    }

    /// snow_band_table cut to the cell's real relief (band_table_relief): ground_max m the cell's highest ground
    /// (our DEM). Returns (rows, road shares, the 8 bands' depth bins for the next call's prev_bins).
    #[pyfunction]
    pub fn snow_band_table_relief(bands: Vec<Vec<i64>>, prev_bins: Vec<i64>, road_conds: Vec<u8>, ground_max: i64)
                                  -> PyResult<(Vec<Vec<i64>>, Vec<i64>, Vec<i64>)> {
        let t = band_rows(&bands)?;
        let z_cell = (bands[2][0] - BAND_DZ[2] as i64) as i32;
        let (rows, bins) = band_table_relief(&t, z_cell, &prev_bins, ground_max);
        Ok((rows.iter().map(|r| r.to_vec()).collect(), road_conds.iter().map(|&c| road_share(c)).collect(),
            bins.to_vec()))
    }

    /// W2's frozen-water share 0..8 from the ice thickness mm (snow_state's lake[1]) with hysteresis from prev.
    #[pyfunction]
    pub fn snow_lake_share(ice_mm: i64, prev: i64) -> i64 {
        lake_share(ice_mm, prev)
    }

    /// The wet-road part's condition code (winter off) of a road condition code.
    #[pyfunction]
    pub fn snow_wet_only(cond: u8) -> u8 {
        wet_only(cond)
    }

    /// The plow regime 0..4 of a Koppen-Geiger class (1-30).
    #[pyfunction]
    pub fn snow_regime(koppen: i64) -> i64 {
        regime_of_koppen(koppen)
    }

    /// The determinism hash of n random records from seed (the same on every platform).
    #[pyfunction]
    pub fn snow_selftest(seed: u64, n: usize) -> u64 {
        selftest(seed, n)
    }

    /// The condition names, by code.
    #[pyfunction]
    pub fn snow_conditions() -> Vec<&'static str> {
        CONDITION_NAMES.to_vec()
    }

    pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
        m.add_function(wrap_pyfunction!(snow_state, m)?)?;
        m.add_function(wrap_pyfunction!(snow_preset, m)?)?;
        m.add_function(wrap_pyfunction!(snow_regime, m)?)?;
        m.add_function(wrap_pyfunction!(snow_band_depth, m)?)?;
        m.add_function(wrap_pyfunction!(snow_band_table, m)?)?;
        m.add_function(wrap_pyfunction!(snow_band_table_relief, m)?)?;
        m.add_function(wrap_pyfunction!(snow_lake_share, m)?)?;
        m.add_function(wrap_pyfunction!(snow_wet_only, m)?)?;
        m.add_function(wrap_pyfunction!(snow_selftest, m)?)?;
        m.add_function(wrap_pyfunction!(snow_conditions, m)?)?;
        m.add("SNOW_NF", NF)?;
        m.add("SNOW_MISSING", MISSING)?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn rec(t: i32, p: i32, share: i32, tsurf: i32, hour: i32) -> [i32; NF] {
        let mut r = [MISSING; NF];
        r[F_T2M] = t;
        r[F_TD] = t - 200;
        r[F_PRECIP] = p;
        r[F_SNOWWE] = p * share / 1000;
        r[F_WIND] = 20;
        r[F_SW] = if (8..16).contains(&hour) { 100 } else { 0 };
        r[F_TSURF] = tsurf;
        r[F_RH] = 85;
        r[F_HOUR] = hour;
        r[F_MONTH] = 1;
        r[F_CLOUD] = 80;
        r[F_DEPTH] = 0;
        r
    }

    fn series(spec: &[(usize, i32, i32, i32, i32)]) -> Vec<i32> {
        let mut out = Vec::new();
        let mut h = 0;
        for &(n, t, p, share, ts) in spec {
            for _ in 0..n {
                out.extend_from_slice(&rec(t, p, share, ts, h % 24));
                h += 1;
            }
        }
        out
    }

    const FLAT: Site = Site { z: 300, z_cell: 300, lat_e2: 4500, built: 0, forest: false, aspect: 0 };

    #[test]
    fn tables() {
        assert_eq!(DAY_CURVE.iter().sum::<i64>(), 1000);
        assert_eq!(new_density(0, 0), 119); // 67.9 + 51.3
        assert_eq!(new_density(-1000, 0), 68);
        assert_eq!(new_density(500, 0), 150); // clamped
        assert_eq!(new_density(-1000, 60), 84); // wind packs it
        assert_eq!(new_density(-1000, 200), 128);
        assert_eq!(track(0), 0);
        assert_eq!(track(120), 632);
        assert_eq!(snow_share_wb(-10), 1000);
        assert_eq!(snow_share_wb(75), 500);
        assert_eq!(snow_share_wb(200), 0);
    }

    #[test]
    fn cold_snowfall_accumulates() {
        // 10 h of 1 mm/h water at -5 degC on cold ground: ~10 mm SWE, ~10-14 cm of fresh snow
        let f = series(&[(10, -500, 100, 1000, -500)]);
        let (g, _) = run_ground(&rows(&f), 9, &FLAT);
        assert!(g.swe >= 980 && g.swe <= 1000, "{:?}", g);
        assert!(g.depth() > 1000 && g.depth() < 1500, "{}", g.depth());
        assert!(g.albedo as i64 >= 84_000);
    }

    #[test]
    fn warm_ground_melts_a_dusting() {
        // the same snow on +3 degC ground at +0.5 degC air: little or nothing stays
        let f = series(&[(3, 50, 50, 1000, 300)]);
        let (g, _) = run_ground(&rows(&f), 2, &FLAT);
        assert!(g.depth() < 20, "{:?}", g);
    }

    #[test]
    fn thaw_melts_and_refreezes() {
        let f = series(&[(10, -500, 100, 1000, -500), (12, 300, 0, 0, 200), (6, -500, 0, 0, -500)]);
        let recs = rows(&f);
        let (fresh, _) = run_ground(&recs, 9, &FLAT);
        let (thawed, _) = run_ground(&recs, 21, &FLAT);
        assert!(thawed.swe < fresh.swe, "melt: {:?} {:?}", fresh, thawed);
        assert!(thawed.rho > fresh.rho, "settled: {:?}", thawed);
        let (frozen, _) = run_ground(&recs, 27, &FLAT);
        if frozen.swe > 0 {
            assert!(frozen.crust && frozen.liquid == 0, "{:?}", frozen);
        }
    }

    #[test]
    fn elevation_and_aspect() {
        // a +1.5 degC rain at the cell turns to snow 600 m up; the pole-facing slope keeps more in the sun
        let f = series(&[(12, 150, 100, 1000, 150), (48, -100, 0, 0, -100)]);
        let recs = rows(&f);
        let low = run_ground(&recs, 59, &FLAT).0;
        let high = run_ground(&recs, 59, &Site { z: 900, ..FLAT }).0;
        assert!(high.swe > low.swe + 500, "{:?} {:?}", low, high);
        let f = series(&[(10, -300, 100, 1000, -300), (72, 0, 0, 0, -100)]);
        let recs = rows(&f);
        let north = run_ground(&recs, 81, &Site { aspect: -1, ..FLAT }).0;
        let south = run_ground(&recs, 81, &Site { aspect: 1, ..FLAT }).0;
        assert!(north.swe >= south.swe, "{:?} {:?}", north, south);
        assert!(radiation_index(-1, 4500, 1) < 1000 && radiation_index(1, -4500, 7) > 1000);
    }

    #[test]
    fn bins_hysteresis() {
        assert_eq!(depth_bin(0, -1), 0);
        assert_eq!(depth_bin(50, -1), 1);
        assert_eq!(depth_bin(100, -1), 2);
        assert_eq!(depth_bin(110, 1), 1); // not 15 % past the 1 cm edge yet
        assert_eq!(depth_bin(116, 1), 2);
        assert_eq!(depth_bin(90, 2), 2); // not 15 % under it
        assert_eq!(depth_bin(84, 2), 1);
        assert_eq!(depth_bin(7000, 0), 6);
        assert_eq!(depth_bin(0, 6), 0);
    }

    #[test]
    fn salted_motorway_clears_residential_packs() {
        // 8 h of snow at -4 degC (pavement -3) in an M2 climate, then 12 dry hours
        let f = series(&[(8, -400, 150, 1000, -300), (12, -400, 0, 0, -300)]);
        let out = run_roads(&rows(&f), 19, &FLAT, 2);
        let p0 = out[0];
        let p3 = out[3];
        assert!(matches!(p0.cond, DRY | DAMP | WET | SALT_WET), "P0 {:?}", p0);
        assert!(matches!(p3.cond, PACKED | LOOSE | PACKED_ICY), "P3 {:?}", p3);
        assert!(p3.depth > p0.depth);
        // a heavy fall in an M3 climate: the unsalted tertiary is plowed (banks) and gritted
        let f = series(&[(8, -800, 300, 1000, -700), (6, -800, 0, 0, -700)]);
        let out = run_roads(&rows(&f), 13, &FLAT, 3);
        assert!(out[2].banks > 0 && out[2].grit, "P2 {:?}", out[2]);
    }

    #[test]
    fn no_fleet_in_m0() {
        let f = series(&[(8, -400, 150, 1000, -300), (12, -400, 0, 0, -300)]);
        let out = run_roads(&rows(&f), 19, &FLAT, 0);
        assert_eq!(out[0].banks, 0);
        assert!(out[3].depth > 0);
    }

    #[test]
    fn bridges_freeze_first() {
        // a wet road (rain at +1 degC) then a clear night with pavement at +1 degC: the deck (2 degC colder) ices
        let f = series(&[(4, 200, 100, 0, 200), (6, 50, 0, 0, 100)]);
        let recs = rows(&f);
        // night hours: start at local 20
        let mut f2 = Vec::new();
        for (i, r) in recs.iter().enumerate() {
            let mut r = r.to_vec();
            r[F_HOUR] = ((20 + i) % 24) as i32;
            r[F_SW] = 0;
            f2.extend_from_slice(&r);
        }
        let out = run_roads(&rows(&f2), 9, &FLAT, 0);
        assert!(matches!(out[3].cond, WET | DAMP | DRY), "road {:?}", out[3]);
        assert!(matches!(out[CLASSES + 3].cond, BLACK_ICE | ICE | FROST), "deck {:?}", out[CLASSES + 3]);
    }

    #[test]
    fn water_film_and_evaporation() {
        // Gallaway's film by rain rate, flat beyond 50 mm/h; the air's evaporation by the deficit and the wind
        assert_eq!(rain_film(0), 0);
        assert_eq!(rain_film(100), 0);
        assert_eq!(rain_film(200), 9);
        assert_eq!(rain_film(1000), 104);
        assert_eq!(rain_film(20_000), 348);
        assert_eq!(air_evap(-200, -100, 20), 0); // under the dew point: none
        assert_eq!(air_evap(1000, 0, 20), 13); // 10 degC over it in 2 m/s: 0.135 mm/h
        assert!(air_evap(1000, 0, 80) > air_evap(1000, 0, 20));
    }

    /// Records from (hours, t, td, rain, sw, tsurf, hour of the first) runs: wind 2 m/s, no snow.
    fn wx(spec: &[(usize, i32, i32, i32, i32, i32, i32)]) -> Vec<i32> {
        let mut out = Vec::new();
        for &(n, t, td, p, sw, ts, h0) in spec {
            for k in 0..n {
                let mut r = rec(t, p, 0, ts, (h0 + k as i32) % 24);
                r[F_TD] = td;
                r[F_SW] = sw;
                out.extend_from_slice(&r);
            }
        }
        out
    }

    #[test]
    fn a_shower_dries_in_the_sun() {
        // 2 h of 5 mm/h rain at +15 degC, then sun (600 W/m2, the pavement +22, the dew point +12): every class dry
        // within 2 h (it held 20 mm of water and a residential street stayed wet 10 h before the film cap)
        let f = wx(&[(2, 1500, 1400, 500, 100, 1500, 10), (2, 1800, 1200, 0, 600, 2200, 12)]);
        let out = run_roads(&rows(&f), 3, &FLAT, 2);
        for (k, o) in out.iter().enumerate() {
            assert_eq!(o.cond, DRY, "class {k} {:?}", o);
        }
    }

    #[test]
    fn a_humid_night_keeps_a_wet_road_then_black_ice() {
        // 6 h of 2 mm/h rain at +5 degC, then a calm humid night cooling 0.6 degC an hour (the dew point 1 degC under
        // the air): the quiet residential street stays wet into the night and refreezes as black ice (a thin glaze),
        // not thick ice
        let mut spec = vec![(6usize, 500, 450, 200, 100, 500, 12)];
        for k in 0..16 {
            let ts = 500 - k * 60;
            spec.push((1, ts, ts - 100, 0, 0, ts, (18 + k) % 24));
        }
        let f = wx(&spec);
        let recs = rows(&f);
        let wet_at_22 = run_roads(&recs, 10, &FLAT, 2);
        assert!(matches!(wet_at_22[3].cond, WET | DAMP), "P3 at 22 h {:?}", wet_at_22[3]);
        let out = run_roads(&recs, 21, &FLAT, 2);
        assert_eq!(out[3].cond, BLACK_ICE, "P3 {:?}", out[3]);
        assert_eq!(out[CLASSES + 3].cond, BLACK_ICE, "P3 deck {:?}", out[CLASSES + 3]);
    }

    /// The forcing of a_humid_night_keeps_a_wet_road_then_black_ice: 6 h of rain at +5 degC (from 12:00), then a calm
    /// humid night to 09:00, 0.6 degC colder every hour.
    fn wet_evening() -> Vec<(usize, i32, i32, i32, i32, i32, i32)> {
        let mut spec = vec![(6usize, 500, 450, 200, 100, 500, 12)];
        for k in 0..16 {
            let ts = 500 - k * 60;
            spec.push((1, ts, ts - 100, 0, 0, ts, (18 + k) % 24));
        }
        spec
    }

    #[test]
    fn wet_decks_are_salted_before_a_freeze() {
        // (#1641) no snow in the forecast, but a wet evening before a freezing night: a crew treats its decks then too.
        // The salted classes' decks stay ice-free, the unsalted street's deck is black ice as before
        let f = wx(&wet_evening());
        let out = run_roads(&rows(&f), 21, &FLAT, 2);
        for k in 0..3 {
            let deck = out[CLASSES + k];
            assert!(!matches!(deck.cond, BLACK_ICE | ICE | WET_ICE), "P{k} deck {:?}", deck);
        }
        assert_eq!(out[CLASSES + 3].cond, BLACK_ICE, "P3 deck {:?}", out[CLASSES + 3]);
    }

    /// The roads' own states over records (run_roads' loop) and the hours each was dosed.
    fn states(f: &[i32], regime: i64) -> (Vec<[Road; 2 * CLASSES]>, [usize; 2 * CLASSES]) {
        let recs = rows(f);
        let (mut roads, mut doses, mut out) = ([Road::default(); 2 * CLASSES], [0; 2 * CLASSES], Vec::new());
        for i in 0..recs.len() {
            let h = downscale(recs[i], &FLAT);
            let treat = look_ahead(&h, recs[i + 1..].iter().map(|r| downscale(r, &FLAT)), regime, &roads);
            for (k, road) in roads.iter_mut().enumerate() {
                let had = road.salt;
                road.step(&h, k % CLASSES, k >= CLASSES, regime, treat[k]);
                doses[k] += (road.salt > had) as usize;
            }
            out.push(roads);
        }
        (out, doses)
    }

    #[test]
    fn a_dry_road_gets_no_salt_before_a_dry_freeze() {
        // 12 h at +5 degC, then a night down to -7, the dew point 8 degC under the pavement: no film, no frost, so no
        // dose, and every road reads as it did
        let mut spec = vec![(12usize, 500, -500, 0, 100, 500, 6)];
        for k in 0..16 {
            let ts = 500 - k * 80;
            spec.push((1, ts, ts - 1000, 0, 0, ts, (18 + k) % 24));
        }
        let f = wx(&spec);
        let (all, doses) = states(&f, 2);
        assert_eq!(doses, [0; 2 * CLASSES]);
        assert!(all.iter().flatten().all(|r| r.salt + r.water + r.ice + r.frost == 0));
        assert!(run_roads(&rows(&f), f.len() / NF - 1, &FLAT, 2).iter().all(|o| o.cond == DRY));
        // rain that has dried off before the freeze: a wet road at noon in sun and dry air, the freeze 6 h later
        let f = wx(&[(1, 1500, 1400, 100, 100, 1500, 11), (6, 1500, 0, 0, 500, 1500, 12),
                     (6, -300, -1300, 0, 0, -300, 18)]);
        assert_eq!(states(&f, 2).1, [0; 2 * CLASSES]);
    }

    #[test]
    fn no_dose_below_minus_nine() {
        // a wet road freezes at once at -12 degC: salt does not work there, so none is spread; at -5 degC it is
        let deck = Road { water: 40, ..Road::default() };
        for (ts, dosed) in [(-1200, false), (-500, true)] {
            let h = Hour { t: ts, td: ts - 100, tsurf: ts, wind: 20, hour: 2, month: 1, ..Hour::default() };
            let treat = look_ahead(&h, std::iter::repeat(h), 2, &[deck; 2 * CLASSES]);
            for k in [0, CLASSES, CLASSES + 1] {
                let mut r = deck;
                assert!(treat[k]);
                r.step(&h, k % CLASSES, k >= CLASSES, 2, true);
                assert_eq!((r.salt > 0, r.ice > 0), (dosed, !dosed), "road {k} at {ts}: {:?}", r);
            }
            assert!(!treat[3], "an unsalted class");
        }
    }

    #[test]
    fn a_deck_freezes_ahead_of_its_road() {
        // the pavement goes to +1 degC in 3 h: the deck (2 degC colder at night) is due, the road beside it is not
        let at = |ts: i64| Hour { t: ts, td: ts - 500, tsurf: ts, wind: 20, hour: 2, month: 1, ..Hour::default() };
        let next = [300, 200, 100, 100, 100, 100, -500];
        let (dry, wet) = ([Road::default(); 2 * CLASSES], [Road { water: 40, ..Road::default() }; 2 * CLASSES]);
        let treat = look_ahead(&at(400), next.iter().map(|&t| at(t)), 2, &wet);
        assert!(treat[CLASSES + 1] && !treat[1]); // (the 7th hour is past the window)
        assert!(!look_ahead(&at(400), next.iter().map(|&t| at(t)), 2, &dry)[CLASSES + 1], "a dry deck");
        // rain on the way to the freeze: due while still dry
        let mut wet_next = next.map(at);
        wet_next[1].rain = 50;
        assert!(look_ahead(&at(400), wet_next.into_iter(), 2, &dry)[CLASSES + 1]);
        // and nobody salts where there is no fleet
        assert!(look_ahead(&at(400), wet_next.into_iter(), 0, &wet) == [false; 2 * CLASSES]);
    }

    #[test]
    fn a_treated_deck_dries_in_a_long_cold_spell() {
        // the wet evening, then ten days below 0 degC with sun by day and hoar frost every night: the salted decks are
        // dosed a few times, not every hour, never ice, and are dry or damp every afternoon
        let mut spec = wet_evening();
        for _day in 0..10 {
            for hr in 10..34 {
                let h = hr % 24;
                let sun = (8..16).contains(&h);
                let sw = if sun { 400 - 50 * (h as i32 - 12).abs() } else { 0 };
                let (t, td) = if sun { (-200, -800) } else { (-500, -550) };
                spec.push((1, t, td, 0, sw, t, h));
            }
        }
        let f = wx(&spec);
        let (all, doses) = states(&f, 2);
        for k in 0..3 {
            let d = CLASSES + k;
            assert!((1..=6).contains(&doses[d]), "P{k} deck dosed {} times", doses[d]);
            for (i, r) in all.iter().enumerate() {
                let h = downscale(rows(&f)[i], &FLAT);
                let veh = AADT[k] * DAY_CURVE[h.hour as usize] / 1000;
                let cond = r[d].out(pavement(&h, veh, true)).cond;
                assert!(!matches!(cond, BLACK_ICE | ICE | WET_ICE | FROST), "P{k} deck hour {i} {:?}", r[d]);
                if i > 24 && h.hour == 15 {
                    assert!(matches!(cond, DRY | DAMP), "P{k} deck at 15:00, hour {i} {:?}", r[d]);
                }
            }
        }
    }

    #[test]
    fn a_salted_road_takes_the_dew_as_water() {
        // (#1641) air at or above saturation over the pavement: the deposition of the hour melts into the brine, so the
        // salted roads and decks never read frost or ice above -9 degC, on the wet evening's night and through ten
        // days below 0 degC after it; the unsalted street's deck still does. gap: the air, saturated, over the surface;
        // at 0 only the decks are under the dew point, at +0.5 the roads are too
        for gap in [0, 50] {
            let mut spec = wet_evening();
            for hr in 10..250 {
                let sun = (8..16).contains(&(hr % 24));
                let t = if sun { -200 } else { -500 };
                spec.push((1, t, t, 0, if sun { 400 - 50 * (hr % 24 - 12i32).abs() } else { 0 }, t, hr % 24));
            }
            let mut f = wx(&spec);
            for r in f.chunks_exact_mut(NF).skip(6) {
                r[F_T2M] = r[F_TSURF] + gap; // (downscale holds the dew point at the air's)
                r[F_TD] = r[F_T2M];
                let h = downscale(r, &FLAT);
                assert_eq!(h.td - h.tsurf, gap as i64);
            }
            let (all, doses) = states(&f, 2);
            let mut unsalted = [0; 2]; // the P3 deck's hours of frost or ice: the first night, the spell
            let mut street = 0; // ... the P3 road's of frost, in the spell
            for (i, r) in all.iter().enumerate() {
                let h = downscale(rows(&f)[i], &FLAT);
                let cond = |k: usize| {
                    let veh = AADT[k % CLASSES] * DAY_CURVE[h.hour as usize] / 1000;
                    r[k].out(pavement(&h, veh, k >= CLASSES)).cond
                };
                for k in [0, 1, 2, CLASSES, CLASSES + 1, CLASSES + 2] {
                    assert!(!matches!(cond(k), FROST | BLACK_ICE | ICE | WET_ICE), "road {k} hour {i} +{gap} {:?}", r[k]);
                }
                unsalted[(i >= 22) as usize] += matches!(cond(CLASSES + 3), FROST | BLACK_ICE | ICE | WET_ICE) as usize;
                street += (i >= 46 && r[3].frost > 0) as usize;
            }
            assert_eq!(street > 0, gap > 0, "the P3 road's frost at +{gap}: {street} hours");
            assert!(unsalted[0] >= 6 && unsalted[1] >= 120, "P3 deck {unsalted:?} hours");
            assert!((0..3).all(|k| doses[CLASSES + k] <= 12), "{doses:?}");
        }
    }

    #[test]
    fn an_ice_storm_overwhelms_the_salt() {
        // 12 h of freezing rain at -3 degC after a dry day: at 3 mm/h more than the salt can melt in an hour (1.3 mm), so
        // the salted roads and decks glaze over like the street; at 0.5 mm/h they stay wet
        for (p, iced) in [(300, true), (50, false)] {
            let f = wx(&[(12, -100, -500, 0, 0, -100, 0), (12, -300, -300, p, 0, -300, 12)]);
            let out = run_roads(&rows(&f), 23, &FLAT, 2);
            for k in 0..3 {
                for o in [out[k], out[CLASSES + k]] {
                    let want = if iced { matches!(o.cond, ICE | WET_ICE) } else { matches!(o.cond, SALT_WET | WET | DAMP) };
                    assert!(want, "{p}: P{k} {:?}", o);
                }
            }
            assert_eq!(out[3].cond, ICE, "{p}: P3 {:?}", out[3]);
        }
    }

    #[test]
    fn freezing_rain_and_ice_share_the_salts_hour() {
        // at -3 degC a dose melts 1.33 mm an hour: rain that takes it all leaves the old glaze, half of it the rest
        let at = |rain: i64| Hour { t: -300, td: -300, tsurf: -300, wind: 20, hour: 2, month: 1, rain, ..Hour::default() };
        let left = |rain: i64| {
            let mut r = Road { salt: SALT_DOSE, ice: 200, ..Road::default() };
            r.step(&at(rain), 3, false, 0, false);
            r.ice
        };
        assert_eq!([left(0), left(66), left(133), left(233)], [200 - 133, 200 - 67, 200, 300]);
    }

    #[test]
    fn repeated_freezing_drizzle_is_salted() {
        // 0.03 mm of freezing drizzle an hour at -3 degC: every hour's lies as ice at once (Road::step), so the second
        // makes black ice on a street; the salted roads and decks are treated before it
        let drizzle = wx(&[(2, -300, -450, 3, 0, -300, 1)]);
        let recs = rows(&drizzle);
        let out = run_roads(&recs, 1, &FLAT, 2);
        for k in 0..2 * CLASSES {
            assert_eq!(out[k].cond == BLACK_ICE, k % CLASSES > 2, "road {k} {:?}", out[k]);
        }
        // an hour's glaze from before counts: another hour is due, a dry night is not (nor is one that melts first)
        let h = downscale(recs[0], &FLAT);
        let glazed = [Road { ice: 3, ..Road::default() }; 2 * CLASSES];
        let salted: [bool; 2 * CLASSES] = std::array::from_fn(|k| k % CLASSES < 3);
        assert_eq!(look_ahead(&h, std::iter::empty(), 2, &glazed), salted);
        assert_eq!(look_ahead(&h, std::iter::empty(), 2, &[Road::default(); 2 * CLASSES]), [false; 2 * CLASSES]);
        let dry = Hour { rain: 0, td: -1300, ..h };
        for ice in [3, 20] {
            let glazed = [Road { ice, ..Road::default() }; 2 * CLASSES];
            assert_eq!(look_ahead(&dry, std::iter::repeat(dry), 2, &glazed), [false; 2 * CLASSES], "{ice}");
        }
        let sun = Hour { t: 800, td: -200, tsurf: 800, sw: 500, hour: 12, ..dry };
        assert_eq!(look_ahead(&sun, [sun, h].into_iter(), 2, &glazed), [false; 2 * CLASSES]);
        // ten days of dry frost after the drizzle: no more doses than its own
        let mut f = drizzle.clone();
        f.extend_from_slice(&wx(&[(240, -300, -1300, 0, 0, -300, 3)]));
        let (once, all) = (states(&drizzle, 2).1, states(&f, 2).1);
        assert_eq!(all, once);
    }

    #[test]
    fn no_salt_for_a_film_that_is_gone_before_the_freeze() {
        // Codex's third review: 0.1 mm of rain on a motorway at 16:00, dry at 17:00, a freeze at 18:00. The traffic and the
        // air clear the film by 17:00, on the unsalted road (M0) too, so nothing can freeze and no crew goes out. The
        // quiet P2 road is still wet at the freeze: dosed, and black ice where nobody salts
        let f = wx(&[(1, 200, 100, 10, 0, 200, 16), (1, 100, 0, 0, 0, 100, 17), (6, -100, -200, 0, 0, -100, 18)]);
        let (bare, doses) = (states(&f, 0).0, states(&f, 2).1);
        assert_eq!([bare[1][0].water, bare[7][0].ice], [0, 0], "{:?}", bare[1][0]);
        assert_eq!(doses[..3], [0, 0, 1]);
        assert_eq!(run_roads(&rows(&f), 7, &FLAT, 0)[2].cond, BLACK_ICE);
        // a film over what the pavement holds runs off as it does in Road::step: 1.3 mm of rain on a P2 road at 01:00, four
        // dry hours, a freeze at 06:00 of a road that is bare by then
        let f = wx(&[(1, 300, 200, 130, 0, 300, 1), (4, 300, -550, 0, 0, 300, 2), (3, -50, -900, 0, 0, -50, 6)]);
        let (bare, doses) = (states(&f, 0).0, states(&f, 2).1);
        assert_eq!(bare[7][2].ice, 0, "{:?}", bare[4][2]);
        assert_eq!(doses[..3], [0; 3]);
        // but 0.1 mm of freezing rain on the motorway glazes it whatever the traffic, a trace of old salt or none: salted
        let rain = Hour { t: -100, td: -300, tsurf: -100, wind: 10, hour: 17, month: 1, rain: 10, ..Hour::default() };
        for salt in [0, 1] {
            let old = Road { salt, ..Road::default() };
            let mut r = old;
            r.step(&rain, 0, false, 2, false);
            assert!(r.ice as i64 >= BLACK_ICE_MIN && look_ahead(&rain, std::iter::empty(), 2, &[old; 2 * CLASSES])[0], "{salt} {r:?}");
        }
    }

    #[test]
    fn frost_from_before_counts_with_the_nights_next() {
        // two dew events a night, at 22:00 and 05:00, 0.02 mm each, the hours between dry and below 0 degC: no 6 h
        // forecast holds both, but the first one's frost still lies at the second
        let night = |hour: i32| {
            let td = if hour == 22 || hour == 5 { -200 } else { -1300 };
            (1usize, -200, td, 0, 0, -300, hour)
        };
        let f = wx(&(21..30).map(|h| night(h % 24)).collect::<Vec<_>>());
        let (all, doses) = states(&f, 2);
        let out = run_roads(&rows(&f), 8, &FLAT, 2);
        assert_eq!((out[2].cond, out[3].cond), (DRY, FROST), "{:?} {:?}", all[8][2], all[8][3]);
        assert_eq!((doses[2], doses[3]), (1, 0));
        // frost alone is no reason (as a glaze); what thaws on the way does not count
        let dry = Hour { t: -200, td: -1300, tsurf: -300, wind: 20, hour: 2, month: 1, ..Hour::default() };
        let frosted = [Road { frost: 2, ..Road::default() }; 2 * CLASSES];
        let dew = Hour { td: -200, hour: 5, ..dry };
        let thaw = Hour { t: 100, tsurf: 50, ..dry };
        assert!(!look_ahead(&dry, std::iter::repeat(dry), 2, &frosted)[2]);
        assert!(look_ahead(&dry, [dry, dew, dry].into_iter(), 2, &frosted)[2]);
        assert!(!look_ahead(&dry, [thaw, dew, dry].into_iter(), 2, &frosted)[2]);
    }

    #[test]
    fn no_salt_for_frost_the_traffic_wears_off() {
        // ten calm nights with 0.01 mm of dew an hour, the dew point 0.5 degC over the pavement, dry days: on a motorway
        // the traffic keeps the hoar under what reads as frost, so no dose; the quieter salted roads get theirs
        let mut spec = Vec::new();
        for hr in 12..252 {
            let night = !(8..18).contains(&(hr % 24));
            spec.push((1usize, -200, if night { -200 } else { -1300 }, 0, 0, -250, hr % 24));
        }
        let f = wx(&spec);
        let (all, doses) = states(&f, 2);
        assert_eq!(doses[0], 0);
        assert!(all.iter().all(|r| (r[0].frost as i64) < FROST_MIN));
        assert!(doses[1] > 0 && doses[2] > 0, "{doses:?}");
        assert!(all.iter().all(|r| (r[1].frost.max(r[2].frost) as i64) < FROST_MIN));
        assert!(all.iter().any(|r| r[3].frost as i64 >= FROST_MIN), "the unsalted street's");
    }

    /// The 240 h window from hour s of a long record, its first depth the ground's own there (the model's).
    fn window(f: &[i32], s: usize) -> Vec<i32> {
        let mut w = f[s * NF..(s + 240) * NF].to_vec();
        w[F_DEPTH] = (run_ground(&rows(f), s, &FLAT).0.depth() / 10) as i32;
        w
    }

    #[test]
    fn an_unplowed_road_keeps_lying_snow_past_the_window() {
        // 40 cm in 10 h, then dry days at -6 degC: as the fall leaves the 10-day window, hour by hour, the unplowed
        // classes stay snow-covered as before, with no jump in depth; the plowed ones as before, too
        let f = series(&[(24, -600, 0, 0, -600), (10, -600, 400, 1000, -600), (600, -600, 0, 0, -600)]);
        for regime in 0..=4 {
            let at = |s: usize| run_roads(&rows(&window(&f, s)), 239, &FLAT, regime);
            let inside = at(23); // (the whole fall inside)
            let mut last = inside;
            for s in 24..200 {
                let out = at(s);
                for k in (0..2 * CLASSES).filter(|&k| !plowed(regime, k % CLASSES)) {
                    let (a, b) = (last[k], out[k]);
                    assert!(matches!(b.cond, PACKED | PACKED_ICY | LOOSE), "M{regime} road {k} from {s}: {:?}", b);
                    assert!((b.depth - a.depth).abs() * 5 <= a.depth, "M{regime} road {k} from {s}: {:?} {:?}", a, b);
                    let first = inside[k].depth; // (within a third of the kernel's own over the fall and a day after it)
                    assert!(s > 58 || (b.depth - first).abs() * 3 <= first, "M{regime} road {k} from {s}: {first} {:?}", b);
                }
                last = out;
            }
        }
    }

    #[test]
    fn a_plowed_unsalted_road_keeps_its_packed_layer_past_the_window() {
        // the classes a regime plows but does not salt keep a packed layer for weeks in the cold: as a fall of 40 cm (or
        // 13) in 10 h leaves the 10-day window, hour by hour, their condition stays, and by the 40 cm the edge's, the grit
        // and the lanes' depth too
        for (t, fall) in [-600, -800, -1100].into_iter().flat_map(|t| [(t, 400), (t, 130)]) {
            let f = series(&[(24, t, 0, 0, t), (10, t, fall, 1000, t), (600, t, 0, 0, t)]);
            for (regime, class) in [(2, 3), (3, 2), (3, 3), (4, 1), (4, 2), (4, 3)] {
                let at = |s: usize| run_roads(&rows(&window(&f, s)), 239, &FLAT, regime);
                let inside = at(23); // (the whole fall inside)
                for s in 24..200 {
                    let out = at(s);
                    for k in [class, class + CLASSES] {
                        let (a, b) = (inside[k], out[k]);
                        assert!(matches!(b.cond, PACKED | PACKED_ICY), "{t} {fall} M{regime} road {k} from {s}: {:?}", b);
                        assert_eq!(b.cond, a.cond, "{t} {fall} M{regime} road {k} from {s}");
                        if fall == 400 {
                            assert_eq!((b.edge_cond, b.grit), (a.edge_cond, a.grit), "{t} M{regime} road {k} from {s}");
                            assert!((b.depth - a.depth).abs() * 3 <= a.depth, "{t} M{regime} road {k} from {s}: {:?} {:?}", a, b);
                        }
                    }
                }
            }
        }
    }

    #[test]
    fn the_windows_first_fall_is_not_counted_twice() {
        // Codex's third review: 6 mm of water in one hour, then dry at -6 degC. The window that starts at that hour has the
        // fall in its first record's depth and as its first hour: the unsalted roads lay under both (P4 of M2 at 32, 68 and
        // 39 mm from hours 23, 24 and 25). It is as the window before it, whether the fall came on bare ground or old snow
        for (old, hours) in [(0, 1), (300, 10)] {
            let f = series(&[(14, -600, 0, 0, -600), (hours, -600, old, 1000, -600), (24 - hours, -600, 0, 0, -600),
                             (1, -600, 600, 1000, -600), (300, -600, 0, 0, -600)]);
            for regime in 0..=4 {
                let at = |s: usize| run_roads(&rows(&window(&f, s)), 239, &FLAT, regime);
                let outs = [37, 38, 39].map(at);
                for k in (0..2 * CLASSES).filter(|&k| !salted(regime, k % CLASSES)) {
                    let d = outs.map(|o| o[k].depth);
                    assert!((d[1] - d[0]).abs() * 10 <= d[0], "old {old} M{regime} road {k}: {d:?}");
                    assert!((d[2] - d[0]).abs() * 3 <= d[0], "old {old} M{regime} road {k}: {d:?}"); // (as the other tests')
                }
            }
        }
        // at another height too: 80 mm that all fell in the hour lie on no road before it, up or down the mountain
        let mut f = series(&[(1, -600, 600, 1000, -600), (239, -600, 0, 0, -600)]);
        let bare = [-300, 0, 900].map(|dz| run_roads(&rows(&f), 0, &Site { z: 300 + dz, ..FLAT }, 2));
        f[F_DEPTH] = 80;
        assert_eq!([-300, 0, 900].map(|dz| run_roads(&rows(&f), 0, &Site { z: 300 + dz, ..FLAT }, 2)), bare);
    }

    #[test]
    fn a_trace_of_old_snow_seeds_no_road() {
        // a model depth of a few mm lies on no road for ten days; from 1 cm on the seed fades in, a few mm at a time
        let cold = series(&[(240, -600, 0, 0, -600)]);
        let under = |mm: i32| {
            let mut f = cold.clone();
            f[F_DEPTH] = mm;
            f
        };
        for regime in 0..=4 {
            for mm in [1, 5, 9] {
                assert_eq!(run_roads(&rows(&under(mm)), 239, &FLAT, regime), run_roads(&rows(&cold), 239, &FLAT, regime));
            }
            let mut last = seed_roads(0, 0, regime);
            for mm in 1..=60 {
                let now = seed_roads(mm, 0, regime);
                for (k, (a, b)) in last.iter().zip(&now).enumerate().filter(|(k, _)| !plowed(regime, k % CLASSES)) {
                    let more = b.loose + b.packed - a.loose - a.packed;
                    assert!((0..=20).contains(&more), "M{regime} road {k} at {mm} mm: {:?} {:?}", a, b);
                }
                last = now;
            }
            assert!((0..CLASSES).all(|k| salted(regime, k) || last[k].loose + last[k].packed > 0), "{:?}", last);
        }
    }

    #[test]
    fn seeded_roads_thaw_and_salted_or_bare_ones_start_clean() {
        let lying = |f: &[i32], mm: i32| {
            let mut f = f.to_vec();
            f[F_DEPTH] = mm;
            f
        };
        // ten dry days at -6 degC under 40 cm, then two at +4: cleared
        let cold = series(&[(240, -600, 0, 0, -600)]);
        let thaw = series(&[(240, -600, 0, 0, -600), (48, 400, 0, 0, 400)]);
        for regime in 0..=4 {
            let bare = run_roads(&rows(&cold), 239, &FLAT, regime);
            assert!(bare.iter().all(|o| o.cond == DRY), "{:?}", bare);
            assert_eq!(run_roads(&rows(&lying(&cold, MISSING)), 239, &FLAT, regime), bare);
            let out = run_roads(&rows(&lying(&cold, 400)), 239, &FLAT, regime);
            let gone = run_roads(&rows(&lying(&thaw, 400)), 287, &FLAT, regime);
            for k in 0..2 * CLASSES {
                if salted(regime, k % CLASSES) {
                    assert_eq!(out[k], bare[k], "M{regime} salted road {k}");
                } else {
                    assert!(matches!(out[k].cond, PACKED | PACKED_ICY | LOOSE), "M{regime} road {k} {:?}", out[k]);
                    assert!(matches!(gone[k].cond, DRY | DAMP | WET), "M{regime} road {k} thawed {:?}", gone[k]);
                }
            }
        }
    }

    #[test]
    fn seeded_roads_follow_the_height_and_are_capped() {
        // P4 (M2: nobody plows it) at the cell's height: 40 cm at 100 kg/m3, a tenth of it packed by a day's traffic; more
        // of it higher up, less and then none lower, as the ground's own seed; never over 1 m; a busy M0 road all packed
        let p4 = |mm: i64, dz: i64| seed_roads(mm, dz, 2)[4];
        let total = |r: Road| (r.loose + r.packed, r.edge);
        assert_eq!(total(p4(400, 0)), (4000, 4000));
        assert!((200..800).contains(&p4(400, 0).packed), "{:?}", p4(400, 0));
        assert_eq!([p4(400, 200), p4(400, -200), p4(400, -400)].map(|r| r.edge), [5200, 2000, 0]);
        for (mm, dz) in [(12_000, 0), (12_000, 900), (i32::MAX as i64, 0), (i32::MAX as i64, 3000)] {
            assert_eq!(total(p4(mm, dz)), (10_000, 10_000), "{mm} mm {dz} m");
        }
        // the height first, then the cap: 2 m at 1,500 m is 50 cm on a road at 1,200, as the pack's rows have it
        let row = crate::snowfield::seed_at(&crate::snowfield::seed_profile(&[(1500, 2000)]), 1200);
        assert_eq!((row, total(p4(row, 0))), (500, (5000, 5000)));
        assert_eq!((p4(2000, -300), p4(i32::MAX as i64, -300).edge), (p4(row, 0), 10_000));
        assert_eq!([p4(0, 0), p4(-5, 0), p4(MISSING as i64, 0)], [Road::default(); 3]);
        assert!(seed_roads(400, 0, 0)[0].packed >= 3990);
        assert_eq!(seed_roads(400, 0, 2)[..3], [Road::default(); 3]);
        // plowed but not salted (M2 P3, M4 P1): under the trigger it lies as it fell; over it the kernel's own pass has been:
        // 3 cm packed, a little loose, a tenth at the edge
        let layer = |mm: i64, regime: i64, class: usize| {
            let r = seed_roads(mm, 0, regime)[class];
            (r.loose + r.packed, r.edge)
        };
        assert_eq!([layer(40, 2, 3), layer(25, 4, 1)], [(400, 400), (250, 250)]);
        for (mm, edge) in [(400, 400), (12_000, 1000)] {
            for (regime, class) in [(2, 3), (3, 2), (3, 3), (4, 1), (4, 2), (4, 3)] {
                let r = seed_roads(mm, 0, regime)[class];
                assert_eq!((r.packed, r.edge, r.salt), (1200, edge, 0), "M{regime} P{class}");
                assert!(r.loose < 300, "M{regime} P{class} {:?}", r); // (under the trigger)
            }
        }
    }

    #[test]
    fn deck_ice_goes_in_a_dry_cold_spell() {
        // (#1641) a calm humid night freezes the wet road as black ice, decks first; then three dry, sunny days that
        // stay below 0 degC (air -6 to -2, the dew point -14, 400 W/m2 at midday): the sun and the dry air sublimate
        // the thin glaze and the night's frost, as they dry a wet road, so the deck is not iced for the whole spell.
        // Decks still freeze first (bridges_freeze_first).
        let mut spec = vec![(6usize, 500, 450, 200, 100, 500, 12)];
        for k in 0..16 {
            let ts = 500 - k * 60;
            spec.push((1, ts, ts - 100, 0, 0, ts, (18 + k) % 24));
        }
        for _day in 0..3 {
            for hr in 10..34 {
                let h = hr % 24;
                let sun = (8..16).contains(&h);
                let sw = if sun { 400 - 50 * (h as i32 - 12).abs() } else { 0 };
                let t = if sun { -200 } else { -600 };
                spec.push((1, t, -1400, 0, sw, t, h));
            }
        }
        let f = wx(&spec);
        let recs = rows(&f);
        let n = recs.len();
        let iced = run_roads(&recs, 21, &FLAT, 2);
        assert_eq!(iced[CLASSES + 3].cond, BLACK_ICE, "the night's deck {:?}", iced[CLASSES + 3]);
        // the evening of the spell's first day (its sun 10-15 h over, 18:00): bare
        let out = run_roads(&recs, 22 + 8, &FLAT, 2);
        assert!(matches!(out[CLASSES + 3].cond, DRY | FROST), "deck after a sunny day {:?}", out[CLASSES + 3]);
        // and by the spell's end, at night, still -8 degC on the deck: no ice left to read
        let out = run_roads(&recs, n - 1, &FLAT, 2);
        assert!(!matches!(out[CLASSES + 3].cond, BLACK_ICE | ICE | WET_ICE), "deck at the end {:?}", out[CLASSES + 3]);
        assert!(!matches!(out[3].cond, BLACK_ICE | ICE | WET_ICE), "road at the end {:?}", out[3]);
    }

    #[test]
    fn ice_sublimation_follows_the_vapour_deficit() {
        // (#1641) the table at its own points (Murphy and Koop 2005): -10 degC over ice 260 Pa, over water 286 Pa
        assert_eq!(e_sat(-1000, true).0, 260);
        assert_eq!(e_sat(-1000, false).0, 286);
        // a calm, dry -3 degC pavement under a -14 degC dew point: 2.7 hPa of deficit over ice, 0.029 mm an hour (the
        // 0.6 hPa per degC of air_evap's would give 0.07)
        assert_eq!(ice_sublimation(-300, -1400, 0, 0), 2);
        assert_eq!(air_evap(-300, -1400, 0), 7);
        // 400 W/m2 of sun adds 0.065 mm an hour: 0.094 in all, summed before the rounding
        assert_eq!(ice_sublimation(-300, -1400, 0, 400), 9);
        // the wind's share: 5 m/s, x 3.7
        assert_eq!(ice_sublimation(-300, -1400, 50, 0), 10);
        // below the frost point (-15 degC over ice under a -14 degC dew point): the net is deposition, so none, in the
        // dark at 2 and 8 m/s, and in the sun in an 8 m/s wind, where the
        // deposition nearly cancels the sun's share (Penman's net; the rest rounds to 0); calm, the sun still wins a little
        assert_eq!(ice_sublimation(-1500, -1400, 20, 0), 0);
        assert_eq!(ice_sublimation(-1500, -1400, 80, 0), 0);
        assert_eq!(ice_sublimation(-1500, -1400, 80, 400), 0);
        assert_eq!(ice_sublimation(-1500, -1400, 0, 400), 2);
        // at 0 degC: none (melt's)
        assert_eq!(ice_sublimation(0, -1400, 20, 400), 0);
        // a dew point above 0 degC over a -1 degC deck: the air's 7.6 hPa (+3 degC) over ice's 5.6 deposits, none in
        // the dark; in 400 W/m2 the sun's share still nets 0.02 mm an hour
        assert_eq!(e_air(300), 759);
        assert_eq!(ice_sublimation(-100, 200, 20, 0), 0);
        assert_eq!(ice_sublimation(-100, 300, 20, 400), 2);
    }

    #[test]
    fn a_glaze_under_snow_keeps() {
        // (#1641) sublimation takes a bare glaze only: under a 5 cm cover (an unplowed track, P4's deck, regime 4) the
        // same 3 mm of ice keeps through 8 sunny, dry hours at -3 degC; bare, it goes down
        let sunny = |hour: i64| Hour { t: -300, td: -1400, tsurf: -300, wind: 15, sw: 400 - 50 * (hour - 12).abs(),
                                       hour, month: 1, ..Hour::default() };
        let mut covered = Road { ice: 300, loose: 500, ..Road::default() };
        let mut bare = Road { ice: 300, ..Road::default() };
        for hour in 8..16 {
            covered.step(&sunny(hour), 4, true, 4, false);
            bare.step(&sunny(hour), 4, true, 4, false);
        }
        assert_eq!(covered.ice, 300, "under snow {:?}", covered);
        assert!(bare.ice < 300 - 50, "bare {:?}", bare);
    }

    #[test]
    fn sunlit_freezing_drizzle_keeps_its_glaze() {
        // (#1641) sublimation waits for the precipitation to stop: freezing drizzle on a -2 degC deck at noon glazes it
        let drizzle = Hour { t: -200, td: -250, tsurf: -200, wind: 10, sw: 300, rain: 5, hour: 12, month: 1,
                             ..Hour::default() };
        let mut deck = Road::default();
        deck.step(&drizzle, 4, true, 4, false);
        assert!(deck.ice > 0, "{:?}", deck);
    }

    #[test]
    fn freezing_rain_glazes() {
        let f = series(&[(4, -200, 80, 0, -300)]);
        let out = run_roads(&rows(&f), 3, &FLAT, 0);
        assert!(matches!(out[3].cond, ICE | BLACK_ICE), "{:?}", out[3]);
    }

    #[test]
    fn presets_run() {
        for (name, want) in [("light", [DUSTING, LOOSE, PACKED, SLUSH, WET, SALT_WET, DAMP]),
                             ("ice", [ICE, BLACK_ICE, WET_ICE, FROST, ICE, ICE, ICE])] {
            let (f, regime, z, lat) = preset(name).unwrap();
            let n = f.len() / NF;
            let site = Site { z, z_cell: z, lat_e2: lat, built: 0, forest: false, aspect: 0 };
            let (g, roads, bands, lake) = state(&f, n - 1, &site, regime, -1);
            assert!(lake[0] > 0, "{name}: cold hours give degree-days");
            assert!(roads.iter().take(CLASSES).any(|o| want.contains(&o.cond)), "{name}: {:?}", roads);
            if name == "light" {
                assert!(g[0] >= 100 && g[8] >= 2, "{name}: {:?}", g); // a light cover, D2
                assert!(bands[2][0] > 0);
            } else {
                assert!(roads.iter().all(|o| matches!(o.cond, ICE | BLACK_ICE | WET_ICE | FROST)), "{:?}", roads);
            }
        }
        assert!(preset("nope").is_none());
    }

    #[test]
    fn band_read() {
        let mut bands = [[0i64; 4]; 8];
        for (b, row) in bands.iter_mut().enumerate() {
            *row = [b as i64 * 100, b as i64 * 50, 0, 5];
        }
        assert_eq!(band_depth(&bands, 0, -1), 200);
        assert_eq!(band_depth(&bands, 75, -1), 250);
        assert_eq!(band_depth(&bands, 75, 0), (250 + 125) / 2);
        assert_eq!(band_depth(&bands, -1000, 1), 0);
        assert_eq!(band_depth(&bands, 9000, -1), 700);
    }

    #[test]
    fn w2_table_and_lake() {
        let mut bands = [[0i64; 4]; 8];
        for (b, row) in bands.iter_mut().enumerate() {
            *row = [b as i64 * 300, b as i64 * 300, 0, 30];
        }
        let t = band_table(&bands, 1000, &[-1; 8]);
        assert_eq!(t[0], [700, 0, 0, 0]); // no snow: no age either
        assert_eq!(t[1], [850, 7, 2, 1]); // 3 cm: light, D2, settled (30 h)
        assert_eq!(t[7][1..], [8, 4, 1]); // 21 cm: D4
        bands[1] = [450, 450, 0, 30]; // 4.5 cm after D3: not 15 % under its 5 cm edge, held
        assert_eq!(band_table(&bands, 1000, &[0, 3, 3, 3, 3, 3, 3, 4])[1][2], 3);
        assert_eq!(band_table(&bands, 1000, &[-1; 8])[1][2], 2);
        assert_eq!(road_share(LOOSE), 8);
        assert_eq!(road_share(SALT_WET), 0);
        assert_eq!(isqrt(0), 0);
        assert_eq!(isqrt(99), 9);
        assert_eq!(isqrt(100), 10);
        assert_eq!(isqrt(1 << 40), 1 << 20);
        // ten days at -10 degC: 100 degC days -> 2.7 * 10 = 27 cm
        let f = series(&[(240, -1000, 0, 0, -1000)]);
        let lake = lake_ice(&rows(&f), 239, &FLAT, 0);
        assert_eq!(lake, [10_000, 270, 10]);
        assert_eq!(lake_share(10, -1), 0);
        assert_eq!(lake_share(60, -1), 4);
        assert_eq!(lake_share(200, -1), 8);
        assert_eq!(lake_share(55, 2), 2); // 5.5 cm: not 15 % past the 5 cm edge from 2
        assert_eq!(lake_share(58, 2), 4);
        assert_eq!(lake_share(45, 4), 4); // not 15 % under it
        assert_eq!(lake_share(40, 4), 2);
        assert_eq!(wet_only(PACKED), WET);
        assert_eq!(wet_only(BLACK_ICE), DAMP);
        assert_eq!(wet_only(DAMP), DAMP);
        // a thaw takes it back
        let f = series(&[(48, -500, 0, 0, -500), (72, 500, 0, 0, 500)]);
        assert_eq!(lake_ice(&rows(&f), 119, &FLAT, 0)[0], 0);
    }

    #[test]
    fn band_table_cut_to_relief() {
        // more snow higher up: none at the cell (1000 m), D2 at +150 .. D4 at +1500
        let mut bands = [[0i64; 4]; 8];
        for (b, row) in bands.iter_mut().enumerate() {
            let d = [0, 0, 0, 200, 400, 800, 1200, 1600][b];
            *row = [d, d, 0, 30];
        }
        let full = band_table(&bands, 1000, &[-1; 8]);
        // the cell's ground reaches 1100 m: rows up to 1300 m; the 1300 m band (dz 300, D2 at 4 cm) is AT the top
        let (rows, bins) = band_table_relief(&bands, 1000, &[-1; 8], 1100);
        assert_eq!(rows.len(), 5);
        assert_eq!(&rows[..4], &full[..4]);
        assert_eq!(rows[4], full[4]);
        assert_eq!(bins, full.map(|r| r[2]));
        // ground to 1250 m: top 1450 m, between the 1300 m (4 cm) and 1600 m (8 cm) bands: 6 cm, D3, settled
        let (rows, bins) = band_table_relief(&bands, 1000, &[-1; 8], 1250);
        assert_eq!(rows.len(), 6);
        assert_eq!(rows[5], [1450, 8, 3, 1]);
        assert_eq!(bins[5], 3);
        assert!(rows.iter().all(|r| r[0] <= 1450));
        // a flat lowland cell (ground to 50 m, the cell's model ground at 1000 m: the forcing's own point is higher):
        // one row, the lowest band's state, at the top
        let (rows, _) = band_table_relief(&bands, 1000, &[-1; 8], 50);
        assert_eq!(rows, vec![[250, 0, 0, 0]]);
        // relief above every band: the table as it was
        let (rows, _) = band_table_relief(&bands, 1000, &[-1; 8], 4000);
        assert_eq!(rows, full.to_vec());
        // hysteresis on the cut row from its band's previous bin: 5.2 cm at 1390 m, held at D2 from D2
        let (rows, _) = band_table_relief(&bands, 1000, &[-1, -1, -1, -1, -1, 2, -1, -1], 1190);
        assert_eq!(rows[5], [1390, 7, 2, 1]);
        assert_eq!(band_table_relief(&bands, 1000, &[-1; 8], 1190).0[5], [1390, 8, 3, 1]);
        // a lowland cell whose only snow is the extrapolated upper bands' (London-like: bands from 30 m, the ground
        // to 100 m): no row with snow, none above 300 m
        let mut high = [[0i64; 4]; 8];
        for (b, row) in high.iter_mut().enumerate() {
            let d = [0, 0, 0, 0, 0, 300, 900, 1500][b];
            *row = [d, d, 0, 30];
        }
        assert!(band_table(&high, 30, &[-1; 8]).iter().any(|r| r[1] > 0));
        let (rows, _) = band_table_relief(&high, 30, &[-1; 8], 100);
        assert_eq!(rows.last().unwrap()[0], 300);
        assert!(rows.iter().all(|r| r[1] == 0), "{:?}", rows);
    }

    #[test]
    fn regimes() {
        assert_eq!(regime_of_koppen(1), 0);
        assert_eq!(regime_of_koppen(15), 1);
        assert_eq!(regime_of_koppen(25), 2);
        assert_eq!(regime_of_koppen(26), 3);
        assert_eq!(regime_of_koppen(27), 4);
        assert_eq!(regime_of_koppen(0), 0);
    }

    #[test]
    fn rolling_forecast_matches_scanning_the_following_six_hours() {
        for n in [1, 6, 7, 8, 30, 246] {
            let f = random_records(517, n);
            let recs = rows(&f);
            let site = Site { z: 427, z_cell: 160, lat_e2: 5400, ..Site::default() };
            for regime in 0..=4 {
                let mut roads = start_roads(Lying::of_record(recs[0], &site), recs[0], &site, regime);
                for (i, r) in recs.iter().enumerate() {
                    let h = downscale(r, &site);
                    let treat = look_ahead(&h, recs[i + 1..].iter().map(|r| downscale(r, &site)), regime, &roads);
                    let actual = run_roads(&recs, i, &site, regime);
                    for (k, road) in roads.iter_mut().enumerate() {
                        let bridge = k >= CLASSES;
                        let class = k % CLASSES;
                        road.step(&h, class, bridge, regime, treat[k]);
                        let veh = AADT[class] * DAY_CURVE[h.hour as usize] / 1000;
                        assert_eq!(actual[k], road.out(pavement(&h, veh, bridge)));
                    }
                }
            }
        }
    }

    #[test]
    fn deterministic() {
        assert_eq!(selftest(1, 500), selftest(1, 500));
        assert_ne!(selftest(1, 500), selftest(2, 500));
    }
}
