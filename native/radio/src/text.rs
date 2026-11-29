//! Untrusted text (station names, cities, ICY titles, NWS text, yp genres), cleaned once at ingest (R1_PLAN 5.4;
//! slice S1).
//!
//! Strips C0 / C1 controls, DEL, bidi overrides and isolates (U+202A-202E, U+2066-2069) and other format characters;
//! newlines become spaces; invalid UTF-8 is replaced; cut on character boundaries to 64 characters (names) or 128
//! (titles).
