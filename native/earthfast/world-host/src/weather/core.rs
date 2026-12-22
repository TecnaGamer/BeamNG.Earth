//! Weather calculations with no network, runtime, or wall clock dependency.

// Round the actual binary value to fixed decimal precision, ties to even.
// Scaling by 10^places first can change the nearest decimal at half steps.
pub(super) fn py_round(value: f64, places: usize) -> f64 {
    if value == 0. || !value.is_finite() {
        return value;
    }
    format!("{value:.places$}").parse().unwrap_or(value)
}

pub type Point = (f64, f64);

pub fn cell((lat, lon): Point, step: f64) -> Point {
    let round = |n: f64| {
        let index = (n / step).round_ties_even();
        if index == 0. {
            0.
        } else {
            py_round(index * step, 4)
        }
    };
    (round(lat), round(lon))
}
pub fn distance_m((lat1, lon1): Point, (lat2, lon2): Point) -> f64 {
    let a = lat1.to_radians();
    let b = lat2.to_radians();
    let x = libm::sin((b - a) / 2.);
    let y = libm::sin((lon2 - lon1).to_radians() / 2.);
    let h = x * x + libm::cos(a) * libm::cos(b) * (y * y);
    2. * 6371008.8 * libm::asin(h.sqrt().min(1.))
}
pub fn due(
    inflight: bool,
    retry_at: f64,
    last: Option<(f64, f64, f64)>,
    here: Point,
    now: f64,
    refresh: f64,
    refetch: f64,
) -> bool {
    if inflight || now < retry_at {
        return false;
    }
    last.is_none_or(|(y, x, t)| now - t >= refresh || distance_m((y, x), here) > refetch)
}

#[derive(Clone, Copy)]
pub struct Atmosphere {
    pub lapse: f64,
    pub lcl: f64,
    pub mid_base: f64,
    pub base_min: f64,
    pub base_max: f64,
    pub fog_visibility: f64,
}

pub struct Current {
    pub interval: f64,
    pub rain: f64,
    pub showers: f64,
    pub snowfall: f64,
    pub precipitation: f64,
    pub temperature: f64,
    pub dew: f64,
    pub low: f64,
    pub mid: f64,
    pub elev: f64,
    pub visibility: Option<f64>,
    pub wind: f64,
    pub gust: f64,
}

pub struct Conditions {
    pub rain: f64,
    pub snow: f64,
    pub visibility: Option<f64>,
    pub gust: f64,
    pub base: f64,
    pub agl: f64,
    pub sl_temp: f64,
}

impl Atmosphere {
    pub fn cloud_base(&self, t: f64, td: f64, low: f64, mid: f64, elev: f64) -> Point {
        let lcl = self.lcl * (t - td).max(0.);
        let agl = if low >= mid {
            lcl
        } else {
            (elev + lcl).max(self.mid_base) - elev
        };
        let agl = agl.max(self.base_min).min(self.base_max);
        (elev + agl, agl)
    }
    pub fn derive(&self, c: &Current, floor: Option<(f64, f64)>, fog: bool) -> Conditions {
        let factor = 3600. / if c.interval == 0. { 900. } else { c.interval };
        let mut rain = (c.rain + c.showers) * factor;
        let mut snow = c.snowfall * factor;
        if rain == 0. && snow == 0. && c.precipitation > 0. {
            rain = c.precipitation * factor;
        }
        if let Some((r, s)) = floor {
            if rain < r {
                rain = r
            }
            if snow < s {
                snow = s
            }
        }
        let visibility = if fog {
            Some(
                c.visibility
                    .unwrap_or(self.fog_visibility)
                    .min(self.fog_visibility),
            )
        } else {
            c.visibility
        };
        let (base, agl) = self.cloud_base(c.temperature, c.dew, c.low, c.mid, c.elev);
        Conditions {
            rain: py_round(rain, 3),
            snow: py_round(snow, 3),
            visibility: visibility.map(|v| py_round(v, 1)),
            // Keep the first equal value, including the sign of zero.
            gust: if c.gust > c.wind { c.gust } else { c.wind },
            base: py_round(base, 1),
            agl: py_round(agl, 1),
            sl_temp: py_round(c.temperature + self.lapse * c.elev, 2),
        }
    }
}

/// All hourly observations are sums over the preceding hour. A missing
/// observation is zero. Convert each input to integer micrometres before
/// adding rain and showers, exactly as the game's water balance expects.
pub fn micrometres(mm: f64) -> u32 {
    ((mm * 1000.).round_ties_even() as u32).min(500000)
}
#[derive(Default)]
pub struct History {
    pub t0: Option<i64>,
    pub rain: Vec<u32>,
    pub et0: Vec<u32>,
}
impl History {
    pub fn add(&mut self, time: f64, rain: f64, showers: f64, et0: f64) {
        if self.t0.is_none() {
            self.t0 = Some((time as i64).saturating_sub(3600))
        }
        self.rain
            .push((micrometres(rain) + micrometres(showers)).min(500000));
        self.et0.push(micrometres(et0).min(5000));
    }
    pub fn current_et0(&self, next: Option<f64>) -> Option<u32> {
        next.map(|v| micrometres(v).min(5000))
            .or_else(|| self.et0.last().copied())
    }
}

pub struct Requests {
    pub api: String,
    pub current: String,
    pub hourly: String,
    pub hist: String,
    pub snow: String,
    pub hours: i64,
}
const OPTIONS: &str = "wind_speed_unit=ms&timeformat=unixtime&timezone=auto&cell_selection=land";
impl Requests {
    fn location(&self, (lat, lon): Point) -> String {
        let fixed = |n: f64| {
            if n.is_nan() {
                "nan".into()
            } else {
                format!("{n:.4}")
            }
        };
        format!(
            "{}?latitude={}&longitude={}",
            self.api,
            fixed(lat),
            fixed(lon)
        )
    }
    pub fn current_url(&self, lat_lon: Point, history: bool) -> String {
        let location = self.location(lat_lon);
        let mut url = format!("{location}&current={}&hourly={}", self.current, self.hourly);
        if history {
            url.push(',');
            url.push_str(&self.hist);
        }
        url.push_str("&forecast_hours=1&");
        url.push_str(OPTIONS);
        if history {
            url.push_str(&format!("&past_hours={}", self.hours));
        }
        url
    }
    pub fn hourly_url(&self, lat_lon: Point, past: i64, forecast: i64) -> String {
        format!(
            "{}&hourly={}&past_hours={past}&forecast_hours={forecast}&{OPTIONS}",
            self.location(lat_lon),
            self.snow
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn sum_then_code_floor() {
        let model = Atmosphere {
            lapse: 0.0065,
            lcl: 125.,
            mid_base: 3000.,
            base_min: 200.,
            base_max: 6000.,
            fog_visibility: 800.,
        };
        let c = Current {
            interval: 0.,
            rain: 0.,
            showers: 0.,
            snowfall: 0.,
            precipitation: 0.25,
            temperature: 20.,
            dew: 19.,
            low: 20.,
            mid: 70.,
            elev: 100.,
            visibility: None,
            wind: 14.,
            gust: 5.,
        };
        let w = model.derive(&c, Some((4., 0.)), true);
        assert_eq!(
            (w.rain, w.snow, w.gust, w.visibility),
            (4., 0., 14., Some(800.))
        );
        assert_eq!((w.base, w.agl), (3000., 2900.));
        assert_eq!(model.derive(&c, None, false).rain, 1.);
        let calm = Current {
            wind: 0.,
            gust: -0.,
            ..c
        };
        assert!(model.derive(&calm, None, false).gust.is_sign_positive());
    }
    #[test]
    fn completed_rain() {
        let mut h = History::default();
        h.add(4000., 0.0005, 0.0005, -1.);
        h.add(7600., 1000., 0.1, 0.0015);
        assert_eq!(h.t0, Some(400));
        assert_eq!(h.rain, [0, 500000]);
        assert_eq!(h.et0, [0, 2]);
        assert_eq!(h.current_et0(Some(12.)), Some(5000));
        assert_eq!(h.current_et0(None), Some(2));
    }
    #[test]
    fn refetch_at_exact_boundary() {
        let last = Some((0., 0., 100.));
        assert!(!due(false, 710., last, (0., 0.), 709., 600., 100.));
        assert!(due(false, 710., last, (0., 0.), 710., 600., 100.));
        assert!(!due(true, 710., last, (0., 0.), 710., 600., 100.));
        assert!(!due(false, 0., last, (0., 0.), 200., 600., 0.));
        assert_eq!(cell((-0.05, 0.25), 0.1), (0., 0.2));
    }
}
