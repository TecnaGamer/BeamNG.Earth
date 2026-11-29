//! The stream client and decoder, run only inside weathersynth's live process (R1_PLAN 1.1, 3.1, 3.2, 5.3; slices
//! S2-S4). Python and earthd never connect to a station URL.
//!
//! Per slot thread: resolve and check ([`crate::urlrule`]), connect to the checked address, TLS with SNI set to the
//! host name (rustls, ring, webpki-roots; never a skip-verify option), GET, redirects by hand (each hop checked
//! again), sniff, playlist or HLS, decode into the slot's PCM ring ([`station`], S6). `fixture` (feature `fixture`,
//! never in a release build) serves the same path from files in memory for offline tests and measurements.

pub mod decode;
#[cfg(any(test, feature = "fixture"))]
pub mod fixture;
pub mod hls;
pub mod http;
pub mod icy;
pub mod limits;
pub mod playlist;
pub mod slot;
pub mod sniff;
pub mod station;
pub mod ts;
