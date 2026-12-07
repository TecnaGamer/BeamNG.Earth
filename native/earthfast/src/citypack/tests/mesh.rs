//! fixtures/mesh.json against the Rust mesher (exact: archetypes, bands, triangles and materials; floats within 1e-9 in a design, 1.5e-4 m in a mesh): the fixture's design (classify.json),
//! then classify -> set_drawn_roof -> draw end to end.
use serde_json::Value;
use std::collections::HashMap;
use crate::citypack::classify;
use crate::citypack::geom::P;
use crate::citypack::mesh::{self, Sink};
use crate::citypack::model::{Building, Design};
use crate::citypack::tables::{Atlas, Tables};

fn doc(name: &str) -> Value {
    serde_json::from_str(&crate::citypack::tables::read(&super::fixture(&format!("{name}.gz")))).unwrap()
}

/// (id -> classify.json entry, mesh.json buildings)
fn load() -> (HashMap<String, Value>, Vec<Value>) {
    let c = doc("classify.json");
    let by_id = c["buildings"].as_array().unwrap().iter().map(|b| (b["input"]["id"].as_str().unwrap().to_string(), b.clone())).collect();
    (by_id, doc("mesh.json")["buildings"].as_array().unwrap().clone())
}

fn ring(inp: &Value) -> Vec<P> {
    inp["ring"].as_array().unwrap().iter().map(|q| (q[0].as_f64().unwrap(), q[1].as_f64().unwrap())).collect()
}

fn fs(v: &Value) -> Vec<f64> {
    v.as_array().unwrap().iter().map(|x| x.as_f64().unwrap()).collect()
}

fn us(v: &Value) -> Vec<usize> {
    v.as_array().unwrap().iter().map(|x| x.as_u64().unwrap() as usize).collect()
}

/// None: equal within tolerance; Some(reason). `inexact`: some float differs at all.
fn compare(s: &Sink, want: &Value, inexact: &mut bool) -> Option<String> {
    let looks = want["looks"].as_array().unwrap();
    if looks.len() != s.looks.len() {
        return Some(format!("{} looks vs {}", s.looks.len(), looks.len()));
    }
    for (g, w) in s.looks.iter().zip(looks) {
        if g.0 != w[0].as_str().unwrap() {
            return Some(format!("look {} vs {}", g.0, w[0]));
        }
        for (a, b) in g.1.iter().zip(fs(&w[1])) {
            if (a - b).abs() > 1.5e-4 {
                return Some(format!("tint of {}: {a} vs {b}", g.0));
            }
        }
    }
    if us(&want["T"]) != s.t {
        return Some(format!("T differs ({} vs {} tris)", s.t.len() / 3, want["T"].as_array().unwrap().len() / 3));
    }
    if us(&want["M"]) != s.m {
        return Some("M differs".into());
    }
    for (name, got, w, tol) in [("P", &s.p, &want["P"], 1.5e-4), ("UV", &s.uv, &want["UV"], 1.5e-5)] {
        let w = fs(w);
        if w.len() != got.len() {
            return Some(format!("len {name} {} vs {}", got.len(), w.len()));
        }
        let dp = if name == "P" { 1e4 } else { 1e5 };
        for (i, (a, b)) in got.iter().zip(&w).enumerate() {
            let d = (a - b).abs();
            if d > tol {
                return Some(format!("{name}[{i}]: {a} vs {b}"));
            }
            if ((a * dp).round() / dp - b).abs() > 1e-12 {
                *inexact = true;
            }
        }
    }
    None
}

fn run(designs: impl Fn(&Value) -> Option<Design>, what: &str) {
    let (by_id, ms) = load();
    let at = Atlas::load(&super::data());
    let (mut exact, mut tol, mut bad) = (0, 0, vec![]);
    for m in &ms {
        let id = m["id"].as_str().unwrap();
        let c = &by_id[id];
        let inp = &c["input"];
        let d = designs(c).unwrap_or_else(|| panic!("{id}: no design"));
        for (lod, want) in m["meshes"].as_object().unwrap() {
            let mut s = Sink::new();
            mesh::draw(&mut s, &at, &ring(inp), &d, inp["base_z"].as_f64().unwrap(), inp["bottom_z"].as_f64().unwrap(), lod);
            let mut inexact = false;
            match compare(&s, want, &mut inexact) {
                None if !inexact => exact += 1,
                None => tol += 1,
                Some(e) => bad.push(format!("{id} {lod} ({}, {} floors, roof {}): {e}", d.archetype, d.floors, d.roof)),
            }
        }
    }
    eprintln!("{what}: {exact} exact, {tol} within tolerance, {} fail", bad.len());
    assert!(bad.is_empty(), "{} failures, first: {:#?}", bad.len(), &bad[..bad.len().min(10)]);
}

#[test]
fn meshes_from_fixture_designs() {
    run(|c| serde_json::from_value(c["design"].clone()).ok(), "meshes (fixture designs)");
}

#[test]
fn drawn_roof_matches_fixture() {
    let (by_id, _) = load();
    let t = Tables::load(&super::data()).unwrap_or_else(|e| panic!("{e}"));
    let mut n = 0;
    for c in by_id.values() {
        let inp = &c["input"];
        if c["design"].is_null() {
            continue;
        }
        let b: Building = serde_json::from_value(inp.clone()).unwrap();
        let d = classify::classify(&t, &b).unwrap();
        assert_eq!(mesh::drawn_roof(&ring(inp), &d), c["design"]["roof"].as_str().unwrap(), "{}", inp["id"]);
        n += 1;
    }
    assert!(n > 0);
}

#[test]
fn end_to_end_classify_then_draw() {
    let t = Tables::load(&super::data()).unwrap_or_else(|e| panic!("{e}"));
    run(
        |c| {
            let inp = &c["input"];
            let b: Building = serde_json::from_value(inp.clone()).unwrap();
            let mut d = classify::classify(&t, &b)?;
            let drawn = mesh::drawn_roof(&ring(inp), &d);
            classify::set_drawn_roof(&t, &mut d, drawn);
            if let Some(f) = inp.get("fronts") {
                d.extras.fronts = Some(serde_json::from_value(f.clone()).unwrap());
            }
            Some(d)
        },
        "end to end",
    );
}
