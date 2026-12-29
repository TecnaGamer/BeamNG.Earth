//! Open-Meteo query order is also part of the network cache key.
use std::fmt::Write;

const OPTIONS: &str = "&wind_speed_unit=ms&timeformat=unixtime&timezone=auto&cell_selection=land";

pub struct Requests {
    prefix: String,
    current: [String; 2],
    snow: String,
}

impl Requests {
    // All field names are fixed ASCII identifiers from the weather schema.
    pub fn new(api: &str, current: &str, hourly: &str, hist: &str, snow: &str, hours: i64) -> Self {
        let common = format!("&current={current}&hourly={hourly}");
        Self {
            prefix: format!("{api}?latitude="),
            current: [
                format!("{common}&forecast_hours=1{OPTIONS}"),
                format!("{common},{hist}&forecast_hours=1{OPTIONS}&past_hours={hours}"),
            ],
            snow: format!("&hourly={snow}&past_hours="),
        }
    }

    /// The provider wants all latitudes, then all longitudes, in input order.
    pub fn location<E>(
        &self,
        mut axis: impl FnMut(usize, &mut String) -> Result<(), E>,
    ) -> Result<String, E> {
        let mut url =
            String::with_capacity(self.prefix.len() + self.snow.len() + OPTIONS.len() + 72);
        url.push_str(&self.prefix);
        axis(0, &mut url)?;
        url.push_str("&longitude=");
        axis(1, &mut url)?;
        Ok(url)
    }

    pub fn current(&self, mut url: String, history: bool) -> String {
        url.push_str(&self.current[usize::from(history)]);
        url
    }

    pub fn hourly(&self, mut url: String, past: i64, ahead: i64) -> String {
        // Open-Meteo counts the current hour. The road crew looks ahead
        // by six *additional* hours, even at the end of a local slot.
        let rows = i128::from(ahead) + 1;
        write!(url, "{}{past}&forecast_hours={rows}{OPTIONS}", self.snow).unwrap();
        url
    }
}

pub fn coordinate(out: &mut String, value: f64) {
    if value.is_nan() {
        out.push_str("nan")
    } else {
        write!(out, "{value:.4}").unwrap();
    }
}

pub fn weight(locations: f64, variables: f64, hours: f64) -> f64 {
    let units = variables / 10.;
    locations * 1_f64.max(units).max(units * (hours / 24.) / 14.)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn current_included_once() {
        let q = Requests::new("a", "c", "h", "r", "s", 24);
        let loc = q
            .location::<()>(|i, out| {
                coordinate(out, [-0., 1.03125][i]);
                Ok(())
            })
            .unwrap();
        assert_eq!(loc, "a?latitude=-0.0000&longitude=1.0312");
        for (past, ahead, n) in [
            (240, 6, 7),
            (24, 6, 7),
            (242, 7, 8),
            (26, 7, 8),
            (240, 11, 12),
        ] {
            assert_eq!(
                q.hourly(loc.clone(), past, ahead),
                format!("{loc}&hourly=s&past_hours={past}&forecast_hours={n}{OPTIONS}")
            );
        }
        assert_eq!(
            q.current(loc.clone(), false),
            format!("{loc}&current=c&hourly=h&forecast_hours=1{OPTIONS}")
        );
        assert_eq!(
            q.current(loc.clone(), true),
            format!("{loc}&current=c&hourly=h,r&forecast_hours=1{OPTIONS}&past_hours=24")
        );
    }
    #[test]
    fn two_weeks_inclusive() {
        assert_eq!(weight(3., 12., 247.), weight(3., 12., 336.));
        assert!(weight(3., 12., 337.) > weight(3., 12., 336.));
    }
}
