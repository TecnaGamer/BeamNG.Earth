//! Time decisions shared by the local snow field and single-cell service.
pub(super) mod py;
const HOUR: f64 = 3600.0;
const DAY: f64 = 86400.0;

// As in Python's float floor division, adjust the quotient from the
// remainder. Just flooring now / width loses the slot just before zero.
fn slot(now: f64, width: f64) -> f64 {
    let rem = now % width;
    let whole = ((now - rem) / width).round();
    if rem < 0.0 {
        whole - 1.0
    } else {
        whole
    }
}

fn midnight_after(now: f64) -> f64 {
    ((now / DAY).floor() + 1.0) * DAY
}

// Rows may be missing. Age is measured from the clock, not by counting
// records back from the selected row. Preserve the tail for the forecast.
#[derive(Debug, PartialEq)]
struct Window {
    first: usize,
    current: usize,
}

fn current_row<E>(
    n: usize,
    hour: f64,
    at: impl Fn(usize) -> Result<f64, E>,
) -> Result<Option<usize>, E> {
    // The cache normally holds only a few future hours. Search from that end.
    for i in (0..n).rev() {
        if at(i)? <= hour {
            return Ok(Some(i));
        }
    }
    Ok(None)
}

fn window<E>(
    n: usize,
    now: f64,
    past: i64,
    at: impl Fn(usize) -> Result<f64, E>,
) -> Result<Option<Window>, E> {
    let hour = slot(now, HOUR) * HOUR;
    let Some(last) = current_row(n, hour, &at)? else {
        return Ok(None);
    };
    let threshold = hour - HOUR * past as f64;
    let mut first = 0;
    while first < last && at(first)? < threshold {
        first += 1;
    }
    Ok(Some(Window {
        first,
        current: last - first,
    }))
}

// The service treats a nonpositive failure count as the first retry.
// Ring callers count from one, but their public helper also accepts zero.
fn delay(fails: i64, initial: f64, cap: f64, service: bool) -> f64 {
    let exponent = fails
        .saturating_sub(1)
        .clamp(if service { 0 } else { -1075 }, 60);
    let factor = libm::scalbn(1.0, exponent as i32);
    let wait = initial * factor;
    if wait < cap {
        wait
    } else {
        cap
    }
}

fn held(now: f64, since: f64, until: f64) -> bool {
    // A clock reset before the last attempt cancels the old wait.
    since <= now && now < until
}

#[cfg(test)]
mod tests {
    use super::*;
    fn select(times: &[i64], now: f64) -> Option<Window> {
        window(times.len(), now, 240, |i| Ok::<_, ()>(times[i] as f64)).unwrap()
    }
    #[test]
    fn clock_seed_survives_gaps_and_future_rows() {
        let ticks = [-241, -239, -1, 0, 1].map(|t| t * 3600);
        assert_eq!(
            select(&ticks, 60.),
            Some(Window {
                first: 1,
                current: 2
            })
        );
        assert_eq!(
            select(&[-900000, 3600], 0.),
            Some(Window {
                first: 0,
                current: 0
            })
        );
        assert_eq!(
            select(&[0, 0, 3600, 0], 0.),
            Some(Window {
                first: 0,
                current: 3
            })
        );
        assert_eq!(select(&[1], 0.), None);
        assert_eq!(select(&[], 0.), None);
    }
    #[test]
    fn boundaries_and_clock_reset() {
        assert_eq!(slot(-f64::from_bits(1), HOUR), -1.);
        assert_eq!(slot(-3600., HOUR), -1.);
        assert_eq!(slot(21599.999, 21600.), 0.);
        assert_eq!(midnight_after(-1.), 0.);
        assert_eq!(midnight_after(0.), DAY);
        assert!(!held(99., 100., 115.));
        assert!(held(100., 100., 115.));
        assert!(!held(115., 100., 115.));
    }
    #[test]
    fn bounded_wait_after_days_offline() {
        assert_eq!(delay(0, 15., 300., false), 7.5);
        assert_eq!(delay(0, 15., 300., true), 15.);
        assert_eq!(delay(3, 15., 300., false), 60.);
        assert_eq!(delay(100000, 15., 300., true), 300.);
        assert_eq!(delay(i64::MIN, 15., 300., false), 0.);
    }
}
