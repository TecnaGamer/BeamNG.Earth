//! Which native sources a decoded roads layer was made with (server/roadlayercache.py's key): one hash of the kernels a
//! roads decode runs through and of what they call, made from the sources this module was built from. A change of any
//! other kernel, or of VERSION, keeps the decoded layers on disk.
//!
//! WHOLE: files hashed as they are. ITEMS: functions and constants of files that hold much else (lib.rs, 8000 lines).
//! server/tests/test_roads_decoder.py checks both lists: every `crate::` / `super::` use and every `mod name;` in them stays inside them, and
//! every kernel a decode calls is defined in them.

use sha2::{Digest, Sha256};
use std::sync::OnceLock;

const WHOLE: &[(&str, &str)] = &[
    ("dm.rs", include_str!("dm.rs")),
    ("dmmatmul.rs", include_str!("dmmatmul.rs")),
    ("lanesections.rs", include_str!("lanesections.rs")),
    ("lanesjoin.rs", include_str!("lanesjoin.rs")),
    ("levels.rs", include_str!("levels.rs")),
    ("levelways.rs", include_str!("levelways.rs")),
    ("mapcells.rs", include_str!("mapcells.rs")),
    ("onewayjoin.rs", include_str!("onewayjoin.rs")),
    ("osmjoin.rs", include_str!("osmjoin.rs")),
    ("osmrows.rs", include_str!("osmrows.rs")),
    ("osmtagshards.rs", include_str!("osmtagshards.rs")),
    ("par.rs", include_str!("par.rs")),
    ("polyproject.rs", include_str!("polyproject.rs")),
    ("pmtiles.rs", include_str!("pmtiles.rs")),
    ("roadlanes.rs", include_str!("roadlanes.rs")),
    ("roadnet/cachecols.rs", include_str!("roadnet/cachecols.rs")),
    ("roadnet/lanesplit.rs", include_str!("roadnet/lanesplit.rs")),
    ("roadnet/pyfloat.rs", include_str!("roadnet/pyfloat.rs")),
    ("roadnet/pyobj.rs", include_str!("roadnet/pyobj.rs")),
    ("roadnet/splitlayer.rs", include_str!("roadnet/splitlayer.rs")),
    ("roadnet/widthlanes.rs", include_str!("roadnet/widthlanes.rs")),
    ("roadsmooth.rs", include_str!("roadsmooth.rs")),
    ("tapers.rs", include_str!("tapers.rs")),
    ("textcol.rs", include_str!("textcol.rs")),
    ("waytags.rs", include_str!("waytags.rs")),
    // (the libraries' versions: libm, numpy, zstd)
    ("../Cargo.lock", include_str!("../Cargo.lock")),
];

const ITEMS: &[(&str, &str, &[&str])] = &[
    ("lib.rs", include_str!("lib.rs"), &["RELEASE_MIN", "RINGS_CHUNK_PTS", "contains_points", "e2g_one",
        "ecef_to_frame", "enu_bounds", "enu_rings", "enu_to_geodetic", "enu_to_geodetic_c", "frame_of", "frexp_exp", "g2e_one", "gather_rings", "geodetic_to_enu", "geodetic_to_enu_c", "ldexp1", "lonlat_to_ecef", "py_hypot",
        "release", "ring_chunk", "ring_views", "three"]),
    ("gradesep.rs", include_str!("gradesep.rs"), &["np_interp"]),
    ("junctions.rs", include_str!("junctions.rs"), &["linspace"]),
    ("junctionsnap.rs", include_str!("junctionsnap.rs"), &["np_sum"]),
    ("roadnet/columns.rs", include_str!("roadnet/columns.rs"), &["rule_row_index"]),
    ("roadnet/countries.rs", include_str!("roadnet/countries.rs"), &["np_index"]),
    ("tilecuts.rs", include_str!("tilecuts.rs"), &["clip", "offset_xy"]),
];

/// The top-level `fn name` (to its closing brace in column 0) or `const name` (to its semicolon) of src, LF line ends.
fn item<'a>(src: &'a str, name: &str) -> Option<&'a str> {
    let mut at = 0;
    for line in src.split_inclusive('\n') {
        let head = line.strip_prefix("pub(crate) ").or_else(|| line.strip_prefix("pub ")).unwrap_or(line);
        let is = |kw: &str, ends: &[char]| {
            head.strip_prefix(kw).and_then(|r| r.strip_prefix(name)).is_some_and(|r| r.starts_with(ends))
        };
        let end = if is("fn ", &['(', '<']) {
            "\n}\n"
        } else if is("const ", &[':']) {
            ";"
        } else {
            at += line.len();
            continue;
        };
        return src[at..].find(end).map(|n| &src[at..at + n + end.len()]);
    }
    None
}

/// The hash (32 hex digits), or None when an item is not found (its name changed: the test fails, the caller keys by the
/// whole module).
pub fn digest() -> Option<&'static str> {
    static GOT: OnceLock<Option<String>> = OnceLock::new();
    GOT.get_or_init(|| {
        let mut h = Sha256::new();
        let mut add = |name: &str, text: &str| {
            h.update((name.len() as u64).to_le_bytes());
            h.update(name);
            h.update((text.len() as u64).to_le_bytes());
            h.update(text);
        };
        for (name, src) in WHOLE {
            add(name, &src.replace("\r\n", "\n"));
        }
        for (name, src, items) in ITEMS {
            let src = src.replace("\r\n", "\n");
            for it in *items {
                add(&format!("{name}:{it}"), item(&src, it)?);
            }
        }
        Some(h.finalize().iter().take(16).map(|b| format!("{b:02x}")).collect())
    }).as_deref()
}
