//! Station keys (R1_PLAN 2.4; slice S1).
//!
//! `<src>:<id>`, ASCII, at most 64 bytes, one grammar per source: `fcc:<facility id>` (fallback `fcc:<CALL>-<FM|AM>`),
//! `wd:Q<digits>`, `rb:<lowercase stationuuid>`, `ice:<16 hex>` (sha256 of server_name and listen_url),
//! `nwr:<call>`, plus the unofficial directories' keys (user decisions, 2026-11-28). Parse, format, and the canonical
//! choice among a merged station's aliases (fcc > wd > rb > ice). Keys travel between players in R2; URLs never do.
