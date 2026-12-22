//! Rules shared by the server's preflight and its supervisor. Wall-clock timestamps
//! can arrive out of order (clock adjustments), including more than one full budget.
#[derive(Clone, Copy)]
pub struct Window {
    pub most: isize,
    pub seconds: f64,
}

#[derive(Debug, PartialEq, Eq)]
pub struct RestartDisabled;

impl Window {
    pub fn recent(self, now: f64, t: f64) -> bool {
        now - t < self.seconds
    }

    pub fn allows(self, count: usize) -> bool {
        self.most > 0 && count < self.most as usize
    }

    /// Index in the input history of the last restart that must expire before another
    /// is allowed. Select in linear time without sorting or disturbing the real history.
    pub fn blocking(self, times: &mut [(f64, usize)]) -> Result<Option<usize>, RestartDisabled> {
        if self.allows(times.len()) {
            return Ok(None);
        }
        if self.most <= 0 {
            return Err(RestartDisabled);
        }
        let i = times.len() - self.most as usize;
        let (_, t, _) = times.select_nth_unstable_by(i, |a, b| {
            // The strict recent() comparison already excluded NaNs. Keep stable
            // ties so equal int and float timestamps retain the original type.
            a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal)
        });
        Ok(Some(t.1))
    }
}

pub struct Ground {
    pub grid: &'static str,
    pub source: &'static str,
}

impl Ground {
    pub fn saved(grid: Option<bool>, light: bool, photos: bool, version: f64, since: f64) -> Self {
        Self {
            // A present but invalid setting also suppresses the quality preset.
            grid: if grid.unwrap_or(light) { "2" } else { "1" },
            // Older files have the obsolete experimental switch, not a choice of photos.
            source: if photos && version >= since {
                "photos"
            } else {
                "generated"
            },
        }
    }
    pub fn grid_override(&self) -> Option<&'static str> {
        (self.grid == "2").then_some("2")
    }
    pub fn source_override(&self) -> Option<&'static str> {
        (self.source == "photos").then_some("off")
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn boundary_and_clock_skew() {
        let w = Window {
            most: 2,
            seconds: 10.0,
        };
        assert!(!w.recent(20.0, 10.0));
        assert!(w.recent(20.0, 10.01));
        assert!(w.recent(20.0, 25.0));
        assert!(!w.recent(20.0, f64::NAN));
        assert!(w.recent(20.0, f64::INFINITY));
        assert_eq!(w.blocking(&mut [(4.0, 0)]), Ok(None));
        assert_eq!(w.blocking(&mut [(4.0, 0), (3.0, 1), (4.0, 2)]), Ok(Some(0)));
        assert_eq!(
            Window { most: 0, ..w }.blocking(&mut []),
            Err(RestartDisabled)
        );
    }

    #[test]
    fn order_statistic_matches_stable_sort() {
        let mut times = Vec::new();
        for i in 0..128 {
            times.push((((i * 31) % 9) as f64, i));
            let mut sorted = times.clone();
            sorted.sort_by(|a, b| a.0.total_cmp(&b.0));
            for most in 1..=times.len() + 1 {
                let w = Window {
                    most: most as isize,
                    seconds: 600.0,
                };
                assert_eq!(
                    w.blocking(&mut times.clone()).unwrap(),
                    sorted.iter().rev().nth(most - 1).map(|t| t.1)
                );
            }
        }
    }

    #[test]
    fn old_files_and_explicit_grid() {
        let old = Ground::saved(None, true, true, 3.99, 4.0);
        assert_eq!(old.grid_override(), Some("2"));
        assert_eq!(old.source_override(), None);
        let new = Ground::saved(Some(false), true, true, 4.0, 4.0);
        assert_eq!(new.grid_override(), None);
        assert_eq!(new.source_override(), Some("off"));
    }
}
