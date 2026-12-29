use super::core::{Backoff, NetBreaker, NetBucket, NetBudget, ZeroRate};
use std::sync::{Barrier, Mutex};

#[test]
fn demand_reserves_tokens_but_an_urgent_request_can_use_them() {
    let mut b = NetBucket::new(2., 4., 0.);
    assert_eq!(b.take(0., None, 2.), Ok(Some(0.)));
    assert_eq!(b.take(0., None, 2.), Ok(Some(0.)));
    assert_eq!(b.take(0., Some(0.49), 2.), Ok(None));
    assert_eq!(b.take(0., Some(0.5), 2.), Ok(Some(0.5)));
    assert_eq!(b.take(0., Some(0.), 0.), Ok(Some(0.)));
    assert_eq!(b.level(0.), 1.);
}
#[test]
fn retry_after_extends_a_pause_without_refilling() {
    let mut b = NetBucket::new(2., 5., 0.);
    b.pause(0., 2.);
    b.pause(1., 4.);
    b.pause(1., 3.);
    assert_eq!(b.take(2., None, 0.), Ok(None));
    assert_eq!(b.wait_time(2., 0.), Ok(2.5));
    assert_eq!(b.level(4.), 0.);
    b.set_rate(4., 0.);
    assert_eq!(b.wait_time(5., 0.), Err(ZeroRate));
}
#[test]
fn only_one_worker_probes_a_half_open_host() {
    let mut breaker = NetBreaker::new(2, 10., 3., 4.);
    assert!(!breaker.failure(0.));
    assert!(breaker.failure(10.));
    assert!(!breaker.success());
    let b = Mutex::new(breaker);
    let gate = Barrier::new(8);
    std::thread::scope(|s| {
        let threads: Vec<_> = (0..8)
            .map(|_| {
                s.spawn(|| {
                    gate.wait();
                    b.lock().unwrap().allow(13.)
                })
            })
            .collect();
        let results: Vec<_> = threads.into_iter().map(|t| t.join().unwrap()).collect();
        assert_eq!(
            results.iter().filter(|&&r| r == (true, true, 0.)).count(),
            1
        );
        assert_eq!(
            results.iter().filter(|&&r| r == (false, false, 1.)).count(),
            7
        );
    });
    let mut b = b.into_inner().unwrap();
    b.release_probe();
    assert_eq!(b.allow(13.), (true, true, 0.));
    assert!(b.failure(13.));
    assert_eq!(b.open_until(), 17.);
    assert_eq!(b.allow(17.), (true, true, 0.));
    assert!(b.success());
    assert_eq!(b.open_s(), 3.);
}
#[test]
fn warning_and_rate_change_reset_at_rollover() {
    let mut budget = NetBudget::new(Some(10), Some(15), 0.5, 0.8, 3600.);
    assert_eq!(budget.check(8, "demand", 1.), (false, Some("near"), None));
    assert_eq!(budget.check(10, "urgent", 2.), (true, Some("over"), None));
    assert_eq!(budget.check(10, "demand", 3601.), (false, None, None));
    assert_eq!(
        budget.check(10, "demand", 3602.),
        (false, Some("over"), None)
    );
    assert!(budget.check(15, "urgent", 3602.).2.unwrap().1);
    assert!(budget.reset());
    assert!(!budget.reset());
    assert_eq!(
        budget.check(8, "urgent", 3603.),
        (false, Some("near"), None)
    );
}
#[test]
fn refresh_exponent_stops_growing_after_thirty_doublings() {
    let mut b = Backoff::new(1., Some(1e18));
    assert!(b.failed(0.));
    for _ in 1..80 {
        assert!(!b.failed(1.));
    }
    let end = 1. + (1u32 << 30) as f64;
    assert!(!b.due(end - 1.));
    assert!(b.due(end));
    b.ok();
    assert!(b.due(0.));
    assert!(b.failed(2.));
    assert_eq!(b.until, Some(3.));
}

use super::reply::{counter, Health, Policy, Reply};
const TILE: Policy = Policy {
    binary: true,
    redirect_limited: true,
    slow_ms: Some(50.),
};
fn classify(status: i64, body: &[u8], elapsed: f64) -> Reply {
    TILE.classify::<()>(status, "", body, elapsed, false, || Ok(None))
        .unwrap()
}
#[test]
fn every_code_has_the_right_counter_and_breaker_outcome() {
    for status in -1..=1000 {
        let expected = if (200..600).contains(&status) {
            format!("s{}xx", status / 100)
        } else {
            "errors".to_owned()
        };
        assert_eq!(counter(status), expected);
        let r = classify(status, b"tile", 0.);
        assert_eq!(
            r.health() == Health::Success,
            (200..300).contains(&status) || [304, 404, 410].contains(&status)
        );
        assert_eq!(r.count_as_missing(), [404, 410].contains(&status));
        if (300..400).contains(&status) && status != 304 {
            assert_eq!(r, Reply::Redirect);
        }
    }
}
#[test]
fn strip_only_after_the_prefix_is_cut() {
    for b in 0..=255 {
        let mut body = vec![b];
        body.extend_from_slice(b"<HtMl>");
        assert_eq!(
            matches!(classify(200, &body, 0.), Reply::Html { .. }),
            [9, 10, 11, 12, 13, 32].contains(&b)
        );
    }
    for spaces in 0..=65 {
        let mut body = vec![b' '; spaces];
        body.extend_from_slice(b"<!doCTYpe HTml>");
        assert_eq!(
            matches!(classify(200, &body, 0.), Reply::Html { .. }),
            spaces + 14 <= 64
        );
    }
}
#[test]
fn html_that_counts_as_missing_is_still_an_error() {
    let r = TILE
        .classify::<()>(200, "text/html;charset=utf-8", b"", 1., true, || panic!())
        .unwrap();
    assert_eq!(r, Reply::Html { missing: true });
    assert!(r.count_as_missing());
    assert_eq!(r.health(), Health::Success);
    assert_eq!(classify(200, b"<html>", 1.).health(), Health::Failure);
    assert_eq!(
        Policy {
            binary: false,
            ..TILE
        }
        .classify::<()>(200, "text/html", b"<HTML", 0., false, || panic!())
        .unwrap(),
        Reply::Data
    );
}
#[test]
fn strict_latency_threshold_and_unchanged_body_outcome() {
    assert_eq!(classify(200, b"abc", 0.05), Reply::Data);
    assert_eq!(classify(200, b"abc", 0.05_f64.next_up()), Reply::SlowData);
    assert_eq!(classify(304, b"abc", 1.), Reply::NotModified);
    assert_eq!(classify(200, b"abc", f64::NAN), Reply::Data);
}
#[test]
fn retry_after_clock_is_lazy() {
    for code in 200..600 {
        let res = TILE.classify(code, "", b"", 0., false, || Err("clock"));
        if code == 429 || code == 503 {
            assert_eq!(res, Err("clock"));
            assert_eq!(
                TILE.classify::<()>(code, "", b"", 0., false, || Ok(Some(7.5)))
                    .unwrap()
                    .health(),
                Health::Pause(7.5)
            );
        } else {
            assert!(res.is_ok())
        }
    }
    assert_eq!(classify(503, b"", 0.), Reply::Failed);
    assert_eq!(classify(429, b"", 0.), Reply::Throttled);
    assert_eq!(
        Policy {
            redirect_limited: false,
            ..TILE
        }
        .classify::<()>(302, "", b"", 0., false, || panic!())
        .unwrap(),
        Reply::Failed
    );
}
