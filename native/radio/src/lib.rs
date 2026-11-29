//! Earth Radio for BeamNG.Earth (R1): a location-aware car radio built from real station data.
//!
//! The plan is `~/bnge-tests/earthradio/R1_PLAN.md`. This crate is the Rust side of it. S0 (2026-11-28) is the
//! skeleton only: every module below is empty and documents what goes in it and in which slice. Nothing in the
//! project calls this crate yet, and both users link it only behind an off-by-default Cargo feature
//! (earthfast `radio`, weathersynth `radio`).
//!
//! Layout and features:
//!
//! | Module | Feature | Plan name | Slice |
//! |---|---|---|---|
//! | [`urlrule`] | always | `urlrule.rs` | S1 |
//! | [`key`] | always | `key.rs` | S1 |
//! | [`text`] | always | `text.rs` | S1 |
//! | [`propagation`] | always | `prop.rs` | S9 |
//! | [`horizon`] | always | `horizon.rs` | S9 |
//! | [`tuner`] | always | `tuner.rs` | S9 |
//! | [`dsp`] | always | `rx.rs` | S5 |
//! | [`sources`] | `db` | `db/{rb,fcc,wikidata,icecast,nwr,nws}.rs` + the unofficial directories | S7 |
//! | [`db`] | `db` | `db/region.rs`, `db/build.rs` | S8 |
//! | [`stream`] | `stream` | `stream/*.rs` | S2-S4, S6 (`station`, `fixture`, `slot::Tap`) |
//!
//! Rules every module keeps (R1_PLAN sections 4.2 and 5):
//! - [`urlrule`] is the only code that turns a string into something connectable; `stream::http` connects only to
//!   its `CheckedTarget`.
//! - Untrusted text is cleaned once, at ingest, by [`text`].
//! - Output paths never iterate a hash map (sorted `Vec` or `BTreeMap`); seeds come from the station key's sha256,
//!   never a process hash; maths through `libm`. Audio is not plan-critical, but two players at one spot must hear
//!   the same fades (R2).
//! - No audio is ever recorded, cached, re-hosted or relayed.

#![forbid(unsafe_code)]
#![deny(clippy::disallowed_methods)]

pub mod dsp;
pub mod horizon;
pub mod key;
pub mod propagation;
pub mod text;
#[path = "db/region.rs"]
pub mod region;
pub mod tuner;
pub mod urlrule;
mod unicode;

#[cfg(feature = "db")]
pub mod db;
#[cfg(feature = "db")]
pub mod sources;

#[cfg(feature = "stream")]
pub mod stream;
