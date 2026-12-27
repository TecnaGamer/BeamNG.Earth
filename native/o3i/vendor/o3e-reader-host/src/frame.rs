//! Geographic position of a site. The index pins only the digest of the frame
//! record, so the record itself is accepted by that digest alone.
use crate::{hex, Error::*, Result};
use o3e_reader::{digest::sha256, fmath, tables::parse_manifest};

// GRS80. The WGS 84 ellipsoid differs from it by 0.1 mm at the poles.
const A: f64 = 6378137.;
const F: f64 = 1. / 298.257222101;

/// Origin of the level frame in degrees and metres above the ellipsoid.
/// East, north and up of the site are the tangent axes there.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct AreaFrame {
    pub lat0: f64,
    pub lon0: f64,
    pub h0: f64,
}

// Python float.hex(). The sign, one leading digit, the fraction and a
// binary exponent, all exact in binary64.
fn hexfloat(s: &str) -> Option<f64> {
    let (sign, s) = s.strip_prefix('-').map_or((1., s), |s| (-1., s));
    let (mantissa, exponent) = s.strip_prefix("0x")?.split_once('p')?;
    let (int, tail) = mantissa.split_once('.').unwrap_or((mantissa, ""));
    let exponent: i32 = exponent.parse().ok()?;
    if !matches!(int, "0" | "1")
        || tail.len() > 13
        || !tail.bytes().all(|b| b.is_ascii_hexdigit())
        || !(-1022..=1023).contains(&exponent)
    {
        return None;
    }
    let digits = u64::from_str_radix(&format!("{int}{tail}"), 16).ok()?;
    let scale = 16f64.powi(-i32::try_from(tail.len()).ok()?);
    Some(sign * digits as f64 * scale * 2f64.powi(exponent))
}

pub fn area_frame(record: &[u8], digest: &str) -> Result<AreaFrame> {
    let bad = Integrity("frame-record");
    if format!("sha256:{}", hex(&sha256(record))) != digest {
        return Err(bad);
    }
    let doc = parse_manifest(record).map_err(|_| Integrity("frame-record"))?;
    let quantum = doc.field("crs")?.field("quantum_exp")?.num()?;
    if doc.field("schema")?.str()? != "o3e.frame"
        || doc.field("schema_version")?.num()? != 1.
        || quantum.fract() != 0.
        || !(-30.0..=0.0).contains(&quantum)
    {
        return Err(Unsupported("frame-record"));
    }
    let [x, y, z] =
        crate::site::vector(doc.field("origin_q")?)?.map(|q| q * 2f64.powi(quantum as i32));
    let rows = doc.field("basis_hex")?.list()?;
    let mut basis = [0.; 9];
    if rows.len() != basis.len() {
        return Err(bad);
    }
    for (slot, v) in basis.iter_mut().zip(rows) {
        *slot = hexfloat(v.str()?).ok_or(Integrity("frame-record"))?;
    }

    // Bowring's inverse. Four rounds leave less than a micrometre near the ground.
    let e2 = F * (2. - F);
    let b = A * (1. - F);
    let p = fmath::hypot(x, y);
    let radius = fmath::hypot(p, z);
    if !(6.3e6..6.4e6).contains(&radius) {
        return Err(bad);
    }
    let lon = fmath::atan2(y, x);
    let mut beta = fmath::atan2(z, (1. - F) * p);
    let mut lat = 0.;
    for _ in 0..4 {
        let (s, c) = (fmath::sin(beta), fmath::cos(beta));
        lat = fmath::atan2(z + e2 / (1. - e2) * b * s * s * s, p - e2 * A * c * c * c);
        beta = fmath::atan2((1. - F) * fmath::sin(lat), fmath::cos(lat));
    }
    let (sp, cp, sl, cl) = (
        fmath::sin(lat),
        fmath::cos(lat),
        fmath::sin(lon),
        fmath::cos(lon),
    );
    let h0 = p * cp + z * sp - A * fmath::sqrt(1. - e2 * sp * sp);
    let enu = [
        -sl,
        cl,
        0., // east
        -sp * cl,
        -sp * sl,
        cp, // north
        cp * cl,
        cp * sl,
        sp, // up
    ];
    // A turned or mirrored frame is not the level frame of its origin.
    if basis.iter().zip(enu).any(|(a, b)| (a - b).abs() > 1e-9) {
        return Err(Unsupported("frame-basis"));
    }
    Ok(AreaFrame {
        lat0: lat.to_degrees(),
        lon0: lon.to_degrees(),
        h0,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    // compiler/coordinates.py frame_from_geodetic(10, 20, 100).to_record().
    const RECORD: &str = concat!(
        r#"{"basis_hex":["-0x1.5e3a8748a0bf5p-2","0x1.e11f642522d1cp-1","0x0.0p+0","#,
        r#""-0x1.4e2f2c0fa463bp-3","-0x1.e688521467b66p-5","0x1.f838b8c811c17p-1","#,
        r#""0x1.d9d033a6cb461p-1","0x1.58e869f82dce2p-2","0x1.63a1a7e0b7389p-3"],"#,
        r#""crs":{"crs_id":"EPSG:4978","epoch":"2024.0","horizontal_datum":"WGS 84","#,
        r#""quantum_exp":-17,"realization":"G2296","unit":"m","#,
        r#""vertical_reference":"WGS 84 ellipsoid"},"max_extent_mm":8192000,"#,
        r#""origin_q":[773734017840,281616151733,144214053690],"schema":"o3e.frame","schema_version":1}"#
    );
    const DIGEST: &str = "sha256:11abd12f1ef594dd3fe2fb34f7d36f26520dab570c4d1ca17195985ec901e66a";

    fn read(record: &str) -> Result<AreaFrame> {
        area_frame(
            record.as_bytes(),
            &format!("sha256:{}", hex(&sha256(record.as_bytes()))),
        )
    }

    #[test]
    fn position_of_a_compiler_record() {
        let f = area_frame(RECORD.as_bytes(), DIGEST).unwrap();
        assert!((f.lat0 - 10.).abs() < 1e-8, "{f:?}");
        assert!((f.lon0 - 20.).abs() < 1e-9, "{f:?}");
        assert!((f.h0 - 100.).abs() < 1e-3, "{f:?}");
    }

    #[test]
    fn refuses_other_bytes_and_other_axes() {
        let same_text = RECORD.replace(":", ": ");
        for bytes in [&RECORD[1..], &same_text, ""] {
            assert_eq!(
                area_frame(bytes.as_bytes(), DIGEST),
                Err(Integrity("frame-record"))
            );
        }
        // Resealed records whose axes are not east, north and up.
        let east = &RECORD[..RECORD.find(r#","crs""#).unwrap()];
        for (from, to) in [("[\"-0x", "[\"0x"), ("p-3", "p-4")] {
            assert!(east.contains(from));
            assert_eq!(
                read(&RECORD.replacen(from, to, 1)),
                Err(Unsupported("frame-basis"))
            );
        }
        assert_eq!(
            read(&RECORD.replace("version\":1", "version\":2")),
            Err(Unsupported("frame-record"))
        );
        assert_eq!(
            read(&RECORD.replace("\"origin_q\":[", "\"origin_q\":[1")),
            Err(Integrity("frame-record"))
        );
        for text in ["", "{}", "[1]", r#"{"crs":{}}"#] {
            assert!(read(text).is_err());
        }
    }

    #[test]
    fn python_hex_floats() {
        for (s, x) in [
            ("0x1.8000000000000p+1", 3.),
            ("-0x1.999999999999ap-4", -0.1),
            ("0x0.0p+0", 0.),
            ("0x1.fffffffffffffp+1023", f64::MAX),
        ] {
            assert_eq!(hexfloat(s), Some(x), "{s}");
        }
        for s in [
            "",
            "1",
            "0x1",
            "0x2.0p+0",
            "0x1.0p+1024",
            "0x1.zp+0",
            "nan",
            "inf",
            "0x1.+1p+0",
        ] {
            assert_eq!(hexfloat(s), None, "{s}");
        }
    }
}
