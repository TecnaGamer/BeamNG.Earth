//! fixtures/classify.json: the lookups, then the whole design of every building (exact: archetypes, bands, triangles and materials; floats within 1e-9 in a design, 1.5e-4 m in a mesh).
use serde_json::Value;
use std::collections::HashMap;
use crate::citypack::classify::{self, area, rules};
use crate::citypack::hash::{h01, Key};
use crate::citypack::model::Building;
use crate::citypack::tables::{Limits, Tables, LIMITS};

fn load() -> (Tables, Vec<Value>) {
    let t = Tables::load(&super::data()).unwrap_or_else(|e| panic!("{e}"));
    let doc: Value = serde_json::from_str(&crate::citypack::tables::read(&super::fixture("classify.json.gz"))).unwrap();
    (t, doc["buildings"].as_array().unwrap().clone())
}

/// First difference as a path, or None. Numbers within `tol`; `exact` counts those that differ at all.
fn diff(a: &Value, b: &Value, tol: f64, path: &str, inexact: &mut usize) -> Option<String> {
    match (a, b) {
        (Value::Number(x), Value::Number(y)) => {
            let d = (x.as_f64().unwrap() - y.as_f64().unwrap()).abs();
            if d > 0.0 {
                *inexact += 1;
            }
            (d > tol).then(|| format!("{path}: {x} vs {y}"))
        }
        (Value::Array(x), Value::Array(y)) if x.len() == y.len() => x.iter().zip(y).enumerate().find_map(|(i, (p, q))| diff(p, q, tol, &format!("{path}[{i}]"), inexact)),
        (Value::Object(x), Value::Object(y)) if x.len() == y.len() => x.iter().find_map(|(k, p)| match y.get(k) {
            Some(q) => diff(p, q, tol, &format!("{path}.{k}"), inexact),
            None => Some(format!("{path}.{k}: missing")),
        }),
        _ => (a != b).then(|| format!("{path}: {a} vs {b}")),
    }
}

fn building(inp: &Value) -> Building {
    serde_json::from_value(inp.clone()).unwrap()
}

#[test]
fn seeds_are_h01_of_the_id() {
    let (_, bs) = load();
    for b in &bs {
        let i = &b["input"];
        assert_eq!(h01(0.0, &[Key::S(i["id"].as_str().unwrap())]), i["seed"].as_f64().unwrap());
    }
}

#[test]
fn lookups() {
    let (t, bs) = load();
    let mut bad = vec![];
    for x in &bs {
        let (b, l) = (building(&x["input"]), &x["lookups"]);
        let id = x["input"]["id"].as_str().unwrap();
        let mut err = |what: &str, got: String, want: &Value| {
            if got != want.to_string() {
                bad.push(format!("{id} {what}: {got} vs {want}"));
            }
        };
        err("in_area", area::in_area(&t, b.lat, b.lon).to_string(), &l["in_area"]);
        let (z, zp) = rules::zone_of(&t, b.lat, b.lon);
        err("zone_polygon.id", zp.map_or("null".into(), |p| format!("\"{}\"", p.id)), &l["zone_polygon"].get("id").cloned().unwrap_or(Value::Null));
        err("zone_rule", format!("\"{}\"", z.id), &l["zone_rule"]);
        let off = t.frame.offset(b.lat, b.lon);
        let ok = match (off, l["axis_offset_m"].as_f64()) {
            (Some(a), Some(w)) => (a - w).abs() <= 1e-6,
            (a, w) => a.is_none() && w.is_none(),
        };
        if !ok {
            err("axis_offset", format!("{off:?}"), &l["axis_offset_m"]);
        }
        let q = |s: Option<&str>| s.map_or("null".to_string(), |s| format!("\"{s}\""));
        err("heritage_osm", q(t.frame.heritage_at(b.lat, b.lon)), &l["heritage_osm"]);
        let pk = area::park_at(&t, b.lat, b.lon, t.rules.park.max_cover);
        err("park", q(pk.map(|p| p.id.as_str())), &l["park"]);
        err("open_heights", classify::known::open_floors(&t, b.lat, b.lon).map_or("null".into(), |f| f.to_string()), &l["open_heights_floors"]);
        let nb = zp.filter(|p| p.neighbourhood.is_some());
        err("neighbourhood", q(nb.and_then(|n| n.neighbourhood.as_deref())), &l["neighbourhood"]);
        let year = b.year.filter(|y| *y != 0).unwrap_or_else(|| nb.and_then(|n| n.era).or(z.era).map_or(0, |e| classify::inferred_year(b.seed, e)));
        err("year_used", year.to_string(), &l["year_used"]);
    }
    assert!(bad.is_empty(), "{} lookup mismatches, first: {:?}", bad.len(), &bad[..bad.len().min(8)]);
}

#[test]
fn supermarkets() {
    let (t, bs) = load();
    for x in &bs {
        let b = building(&x["input"]);
        let sm = classify::known::store_at(&t, b.lat, b.lon);
        let want = &x["lookups"]["supermarket"];
        match sm {
            None => assert!(want.is_null()),
            Some(s) => assert!(want["chain"] == s.chain.as_str() && want["format"] == s.format.as_str()),
        }
    }
}

#[test]
fn designs() {
    let (t, bs) = load();
    let (mut exact, mut tol, mut flips) = (0, 0, 0);
    let mut bad = vec![];
    for x in &bs {
        let (inp, want) = (&x["input"], &x["design"]);
        let b = building(inp);
        let id = inp["id"].as_str().unwrap();
        let mut got = classify::classify(&t, &b);
        if let Some(d) = got.as_mut() {
            // the mesher's drawn_roof: a pitched roof on a footprint that is not box-like draws flat
            let ring: Vec<_> = b.ring.iter().map(|q| (q[0], q[1])).collect();
            let drawn = crate::citypack::mesh::drawn_roof(&ring, d);
            if drawn != d.roof {
                flips += 1;
            }
            classify::set_drawn_roof(&t, d, drawn);
            if let Some(f) = inp.get("fronts") {
                d.extras.fronts = Some(serde_json::from_value(f.clone()).unwrap());
            }
        }
        let got = got.map_or(Value::Null, |d| serde_json::to_value(d).unwrap());
        let mut inexact = 0;
        match diff(&got, want, 1e-9, "design", &mut inexact) {
            None if inexact == 0 => exact += 1,
            None => tol += 1,
            Some(e) => bad.push(format!("{id}: {e}")),
        }
    }
    eprintln!("designs: {} exact, {} within tolerance, {} fail ({} pitched roofs flattened by the mesher's drawn_roof)", exact, tol, bad.len(), flips);
    assert!(bad.is_empty(), "{} failures, first: {:#?}", bad.len(), &bad[..bad.len().min(8)]);
}

/// A pack needs only pack.json, rules, archetypes, atlas and area: without the first pack's other tables (zones,
/// neighbourhoods, parks, axis, heritage, stores, incomes, traits, open heights) it still loads and classifies.
#[test]
fn a_pack_needs_only_its_required_tables() {
    let dir = std::env::temp_dir().join(format!("citypack-minimal-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    for f in ["pack.json", "rules.json", "archetypes.json", "atlas.json", "area.json"] {
        std::fs::copy(super::data().join(f), dir.join(f)).unwrap();
    }
    let t = Tables::load(&dir).unwrap_or_else(|e| panic!("{e}"));
    std::fs::remove_dir_all(&dir).ok();
    let (_, bs) = load();
    let mut n = 0;
    for x in &bs {
        let b = building(&x["input"]);
        assert!(t.frame.offset(b.lat, b.lon).is_none() && t.frame.heritage_at(b.lat, b.lon).is_none());
        assert!(classify::known::store_at(&t, b.lat, b.lon).is_none() && classify::known::open_floors(&t, b.lat, b.lon).is_none());
        if let Some(d) = classify::classify(&t, &b) {
            assert!(t.archetypes.contains_key(&d.archetype));
            n += 1;
        }
    }
    assert!(n > 0);
}

/// pack.json's values are what the classifier uses: change one, the designs change with it.
#[test]
fn pack_json_takes_effect() {
    let (mut t, bs) = load();
    let designs = |t: &Tables| -> Vec<(Building, Option<crate::citypack::model::Design>)> {
        bs.iter()
            .map(|x| {
                let b = building(&x["input"]);
                let mut d = classify::classify(t, &b);
                if let Some(d) = d.as_mut() {
                    let ring: Vec<_> = b.ring.iter().map(|q| (q[0], q[1])).collect();
                    let drawn = crate::citypack::mesh::drawn_roof(&ring, d);
                    classify::set_drawn_roof(t, d, drawn);
                }
                (b, d)
            })
            .collect()
    };
    let before = designs(&t);
    let count = |v: &[(Building, Option<crate::citypack::model::Design>)], f: &dyn Fn(&crate::citypack::model::Design) -> bool| {
        v.iter().filter(|(_, d)| d.as_ref().is_some_and(|d| f(d))).count()
    };
    let flat_look = t.pack.flat_roof.as_ref().unwrap().look.0.clone();
    let swapped = count(&before, &|d| d.roof == "flat" && d.roof_look.0 == flat_look);
    let tall = count(&before, &|d| d.floors > 3);
    let stores = count(&before, &|d| t.pack.stores.is_store_archetype(&d.archetype));
    assert!(swapped > 0 && tall > 0 && stores > 0, "{swapped} {tall} {stores}");

    t.pack.trim = "test_trim".into();
    t.pack.max_floors = Some(3);
    t.pack.flat_roof = None;
    t.pack.stores.archetype.clear();
    let after = designs(&t);
    assert_eq!(count(&after, &|d| d.trim.0 == "test_trim"), after.iter().filter(|(_, d)| d.is_some()).count());
    assert_eq!(count(&after, &|d| d.floors > 3), 0);
    assert!(count(&after, &|d| d.roof == "flat" && d.roof_look.0 == flat_look) < swapped);
    assert_eq!(count(&after, &|d| t.pack.stores.is_store_archetype(&d.archetype)), 0);
    eprintln!("pack.json: {swapped} flat roofs swapped, {tall} over 3 floors, {stores} stores' archetypes");
}

/// A copy of the pack's required tables (plus `extra`), each changed by `edit(file, json)`, in a fresh folder.
fn edited_pack(tag: &str, extra: &[&str], edit: impl Fn(&str, &mut Value)) -> std::path::PathBuf {
    let dir = std::env::temp_dir().join(format!("citypack-{tag}-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    for f in ["pack.json", "rules.json", "archetypes.json", "atlas.json", "area.json"].iter().chain(extra) {
        let mut v: Value = serde_json::from_str(&crate::citypack::tables::read(&super::data().join(f))).unwrap();
        edit(f, &mut v);
        std::fs::write(dir.join(f), serde_json::to_string(&v).unwrap()).unwrap();
    }
    dir
}

/// A broken pack fails at load with an error that names the file, never on a footprint.
#[test]
fn a_broken_pack_fails_at_load_naming_the_file() {
    type Edit = Box<dyn Fn(&str, &mut Value)>;
    let cases: Vec<(&str, &[&str], Edit)> = vec![
        ("pack.json", &[], Box::new(|f, v| if f == "pack.json" { v["colour"] = 1.into() })),
        ("pack.json", &[], Box::new(|f, v| if f == "pack.json" { v["landmark_archetype"] = "modern_continuous".into() })),
        ("pack.json", &[], Box::new(|f, v| if f == "pack.json" { v["top_tier"] = "nope".into() })),
        ("rules.json", &[], Box::new(|f, v| if f == "rules.json" { v["tiers"]["mid"] = serde_json::json!([4, 5]) })),
        ("rules.json", &[], Box::new(|f, v| if f == "rules.json" { v["tiers"]["low"] = serde_json::json!([2, 2]) })),
        ("pack.json", &[], Box::new(|f, v| if f == "pack.json" { v["stores"]["archetype"]["box"] = "nope".into() })),
        ("pack.json", &[], Box::new(|f, v| if f == "pack.json" { v["trim"] = "not_a_material".into() })),
        ("rules.json", &[], Box::new(|f, v| if f == "rules.json" { v["zones"][0]["known"].as_object_mut().unwrap().remove("low"); })),
        ("rules.json", &[], Box::new(|f, v| if f == "rules.json" { v["global"][0]["pick"]["nope"] = 1.0.into() })),
        ("rules.json", &[], Box::new(|f, v| if f == "rules.json" { v["global"][0]["when"]["floor"] = 3.into() })),
        ("archetypes.json", &[], Box::new(|f, v| if f == "archetypes.json" {
            let a = v.as_object_mut().unwrap().values_mut().next().unwrap();
            a["families"][0]["ground"] = serde_json::json!([]);
        })),
        ("archetypes.json", &[], Box::new(|f, v| if f == "archetypes.json" {
            let a = v.as_object_mut().unwrap().values_mut().next().unwrap();
            a["families"][0]["upper"] = serde_json::json!(["no_such_band"]);
        })),
        ("parks.json", &["parks.json"], Box::new(|f, v| if f == "parks.json" { v["parks"] = 3.into() })),
        ("area.json", &[], Box::new(|f, v| if f == "area.json" { v["features"] = serde_json::json!([]) })),
    ];
    for (i, (file, extra, edit)) in cases.into_iter().enumerate() {
        let dir = edited_pack(&format!("broken{i}"), extra, edit);
        let got = Tables::load(&dir);
        std::fs::remove_dir_all(&dir).ok();
        match got {
            Ok(_) => panic!("case {i}: {file} broken, but the pack loaded"),
            Err(e) => assert!(e.contains(file), "case {i}: {e:?} does not name {file}"),
        }
    }
}

/// A table past the limits or with a number out of range stops the load, naming the file, before it is indexed.
#[test]
fn an_oversized_or_out_of_range_table_is_refused() {
    let required: Vec<(&str, Vec<u8>)> = ["pack.json", "rules.json", "archetypes.json", "atlas.json", "area.json"]
        .map(|f| (f, std::fs::read(super::data().join(f)).unwrap()))
        .to_vec();
    let load = |file: &str, data: &[u8], limits: &Limits| {
        let mut files: HashMap<&str, &[u8]> = required.iter().map(|(n, d)| (*n, d.as_slice())).collect();
        files.insert(file, data);
        Tables::from_files_within(&files, limits).map(|_| ())
    };
    let gz = |v: Value| {
        let mut e = flate2::write::GzEncoder::new(vec![], flate2::Compression::fast());
        std::io::Write::write_all(&mut e, v.to_string().as_bytes()).unwrap();
        e.finish().unwrap()
    };
    // two rows of heights, one value replaced
    let heights = |key: &str, value: Value| {
        let mut v = serde_json::json!({"scale": 1e6, "lat0": -33400000, "lon0": -70700000,
            "columns": {"dlat": [0, 1], "lon": [0, 1], "floors": [3, 4]}, "tower": {"1": 20}});
        if !key.is_empty() {
            *v.pointer_mut(key).unwrap() = value;
        }
        gz(v)
    };
    let stores = |lat: f64, lon: f64| {
        let s = serde_json::json!({"lat": lat, "lon": lon, "format": "big"});
        serde_json::json!({"stores": [s, s]}).to_string().into_bytes()
    };
    let (h, s) = ("open_heights.json.gz", "supermarkets.json");
    load(h, &heights("", Value::Null), &LIMITS).unwrap();
    load(s, &stores(-33.4, -70.6), &LIMITS).unwrap();

    let tight = |expanded, rows| Limits { expanded, rows };
    let refused = |file: &str, data: &[u8], limits: &Limits, why: &str| match load(file, data, limits) {
        Ok(()) => panic!("{file} ({why}): loaded"),
        Err(e) => assert!(e.contains(file) && e.contains(why), "{e:?}: not {file} / {why}"),
    };
    refused(h, &heights("", Value::Null), &tight(16, 2), "expands past");
    refused(h, &heights("", Value::Null), &tight(1 << 20, 1), "rows");
    refused(s, &stores(-33.4, -70.6), &tight(1 << 20, 1), "rows");
    refused(h, b"plain text, not a gzip file", &LIMITS, "gzip header");
    for (key, value, why) in [
        ("/scale", serde_json::json!(0.0), "scale"),
        ("/lat0", serde_json::json!(91000000), "latitude"),
        ("/lon0", serde_json::json!(181000000), "longitude"),
        ("/columns/dlat/0", serde_json::json!(i64::MIN), "overflows"),
        ("/columns/lon/1", serde_json::json!(i64::MIN), "overflows"),
        ("/columns/floors/0", serde_json::json!(-1), "floors"),
        ("/columns/floors/0", serde_json::json!(1001), "floors"),
        ("/tower/1", serde_json::json!(1001), "floors"),
    ] {
        refused(h, &heights(key, value), &LIMITS, why);
    }
    refused(s, &stores(91.0, -70.6), &LIMITS, "latitude");
    refused(s, &stores(-33.4, 181.0), &LIMITS, "longitude");
    refused("area.json", br#"{"features":[{"properties":{},"geometry":{"type":"Polygon","coordinates":[[[0,0],[1,0],[1,1e9]]]}}]}"#, &LIMITS, "latitude");
    refused("axis.json", br#"{"axis":[[-70.6,-33.4],[1e300,-33.4]],"buffer_m":50}"#, &LIMITS, "latitude");
}

/// pack.json's `top_tier` is the tier of a building above every tier (else the tier reaching highest): with the tiers
/// ending at 20 floors, the fixtures' buildings given 40 floors take the top tier's mixes.
#[test]
fn top_tier_takes_a_building_above_every_tier() {
    let dir = edited_pack("top", &[], |f, v| if f == "rules.json" { v["tiers"]["tower"] = serde_json::json!([15, 20]) });
    let mut t = Tables::load(&dir).unwrap_or_else(|e| panic!("{e}"));
    std::fs::remove_dir_all(&dir).ok();
    let (_, bs) = load();
    let designs = |t: &Tables| -> Vec<Option<String>> {
        bs.iter()
            .map(|x| {
                let mut b = building(&x["input"]);
                (b.floors, b.height) = (Some(40), None);
                classify::classify(t, &b).map(|d| d.archetype)
            })
            .collect()
    };
    assert_eq!((rules::tier(&t, 20), rules::tier(&t, 40)), ("tower", "tower"));
    let highest = designs(&t);
    t.pack.top_tier = None;
    assert_eq!(designs(&t), highest, "top_tier \"tower\" is the default, the tier reaching highest");
    t.pack.top_tier = Some("low".into());
    assert_eq!((rules::tier(&t, 20), rules::tier(&t, 40)), ("tower", "low"));
    let low = designs(&t);
    let changed = highest.iter().zip(&low).filter(|(a, b)| a != b).count();
    assert!(changed > 0, "top_tier changed no design");
    eprintln!("top_tier: {changed} of {} designs change with top_tier low", bs.len());
}

/// area.json may carry an altitude after each position (GeoJSON allows it): ignored.
#[test]
fn area_positions_may_carry_an_altitude() {
    fn add_z(v: &mut Value) {
        match v {
            Value::Array(a) if a.len() == 2 && a.iter().all(Value::is_f64) => a.push(510.0.into()),
            Value::Array(a) => a.iter_mut().for_each(add_z),
            _ => {}
        }
    }
    let dir = edited_pack("xyz", &[], |f, v| if f == "area.json" { v["features"].as_array_mut().unwrap().iter_mut().for_each(|ft| add_z(&mut ft["geometry"]["coordinates"])) });
    let raw = crate::citypack::tables::read(&dir.join("area.json"));
    let t = Tables::load(&dir).unwrap_or_else(|e| panic!("{e}"));
    std::fs::remove_dir_all(&dir).ok();
    assert!(raw.contains(",510.0]"));
    let (t0, bs) = load();
    for x in &bs {
        let b = building(&x["input"]);
        assert_eq!(area::in_area(&t, b.lat, b.lon), area::in_area(&t0, b.lat, b.lon));
    }
}
