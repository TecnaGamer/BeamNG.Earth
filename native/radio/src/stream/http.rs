//! HTTP/1.1 GET over a `Transport` trait (real: TCP to a `CheckedTarget` address plus rustls; tests: scripted).
//! Redirects by hand (at most 5, each through `urlrule`), chunked bodies, `ICY 200`, header / chunk caps, timeouts.
//! No proxies (slice S3).
