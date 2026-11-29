//! The stream URL rule: the only copy (R1_PLAN 5.1; slice S1).
//!
//! Parses a URL, classifies its host and resolves it with a time limit. Returns a `CheckedTarget { host, port, tls,
//! addrs }`, a type only this module can construct, so a connect without the rule does not compile. Rules: http/https
//! only; no userinfo, percent-encoded hosts, control characters, backslashes or UNC / drive paths; ports 1-65535 off
//! the Fetch spec's bad-port list; numeric hosts only as canonical dotted-quad IPv4 or bracketed IPv6 (`127.1`,
//! `0x7f.0.0.1`, `2130706433` refused); every resolved address public (private, loopback, link-local, CGNAT,
//! multicast, documentation, NAT64 / 6to4 / mapped IPv4 checked as their IPv4; one bad address refuses the name);
//! `localhost`, `*.local`, `*.internal`, `*.home.arpa` and bare labels refused before DNS; no proxies; never resolved
//! again for the same connection. The DB build calls the syntactic half on ingest. Tests: `tests/urlrule.rs` with a
//! mock resolver, no sockets (R1_PLAN 5.2).
