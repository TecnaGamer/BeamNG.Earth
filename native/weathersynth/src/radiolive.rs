//! Earth Radio in live-serve (R1_PLAN.md 1.1, 2.3, 3.4; slice S6): the `{"radio": ...}` line, up to 3 stream slots
//! (2 audible, 1 warm) from the `radio` crate's `stream` module, the gains (Music x volume x the realism mix), the
//! thunder ducks on the UTC clock, the 2 s heartbeat fade and the 30 s slot close, the stereo bus and the state
//! line's `radio` part. S0 (2026-11-28) links the crate only, behind the off-by-default `radio` feature: live-serve
//! neither reads radio lines nor opens a connection.

use radio as _;
