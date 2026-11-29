//! Receiver DSP (the plan's `rx.rs`; R1_PLAN 1.1; slice S5).
//!
//! FM blend, high-cut, hiss, multipath dips, soft mute and the tuning burst; AM 4.5 kHz, static, crackle and
//! heterodyne; WB narrowband; bass / treble; the 1050 Hz alert tone. Runs on weathersynth's audio worker: no
//! allocation per block, no NaN or denormals, deterministic for a seed.
