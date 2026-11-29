//! Directory parsers: raw bytes from `server/radio.py` (fetched through netfetch, never by this crate) to typed
//! records (the plan's `db/{rb,fcc,wikidata,icecast,nwr,nws}.rs`; slice S7).
//!
//! Each parser caps rows and field lengths, passes every text field through [`crate::text`] and runs the syntactic
//! half of [`crate::urlrule`] on every stream URL. Malformed input is an error, never a panic.

pub mod fcc;
pub mod icecast;
pub mod iheart;
pub mod nwr;
pub mod nws;
pub mod radiogarden;
pub mod rb;
pub mod streamtheworld;
pub mod tunein;
pub mod wikidata;
