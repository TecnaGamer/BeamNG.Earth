//! The geometry kernel against `fixtures/<pack>/geom.json.gz` (the Python engine's geometry helpers and the three
//! shapely calls on the pack's footprints). Python's own functions: bit-identical. The shapely replacements: same vertex count and
//! positions within TOL (rotation of the ring allowed; the start vertex is counted separately).
use super::json::*;
use crate::citypack::geom::*;
use crate::citypack::shape::*;

const TOL: f64 = 1e-9; // m; the largest deviation seen is 5e-14
const PARAPET_T: f64 = 0.2;
const SETBACK_M: f64 = 2.5;
const SETBACK_MIN_M2: f64 = 16.0;

fn pt2(j: &J) -> Vec<P> {
    j.arr().iter().map(|x| x.pt()).collect()
}

#[test]
fn product_error_is_the_correctly_rounded_residual_without_fma() {
    assert!(!include_str!("../geom.rs").contains("mul_add("), "a fused multiply-add is back in geom.rs");
    let mut x = 0x9E37_79B9_7F4A_7C15u64; // xorshift64
    let mut next = move || {
        x ^= x << 13;
        x ^= x >> 7;
        x ^= x << 17;
        // either sign, a full mantissa, 2^0 down to 2^-400 (hypot's scaled sides are <= 1)
        let m = f64::from_bits((x >> 12) | (1023u64 << 52));
        let e = (x >> 1) % 401;
        let v = m * 0.5 * f64::from_bits((1023 - e) << 52);
        if x & 1 == 0 { v } else { -v }
    };
    for i in 0..200_000 {
        let a = next();
        let b = match i % 3 {
            0 => a,  // the squares of the scaled sides
            1 => -a, // the square of the root, negated
            _ => next(),
        };
        let p = a * b;
        // (== and not bits: a zero residual may differ in sign, and hypot only adds it to a sum)
        assert!(product_error(a, b, p) == libm::fma(a, b, -p), "{a:e} * {b:e}");
    }
}

#[test]
fn small_functions_are_bit_identical() {
    let d = load();
    let u = d.get("units").unwrap();
    let mut n = 0;
    for c in u.get("hypot").unwrap().arr() {
        let i = c.get("in").unwrap();
        let (x, y) = (i.arr()[0].f(), i.arr()[1].f());
        assert!(same_bits(hypot(x, y), c.get("out").unwrap().f()), "hypot({x}, {y})");
        n += 1;
    }
    for c in u.get("cross_segments").unwrap().arr() {
        let p = pt2(c.get("in").unwrap());
        assert_eq!(cross_segments(p[0], p[1], p[2], p[3]), c.get("out").unwrap().b());
        n += 1;
    }
    for c in u.get("dist_to_line").unwrap().arr() {
        let p = pt2(c.get("in").unwrap());
        assert!(same_bits(dist_to_line(p[0], p[1], p[2]), c.get("out").unwrap().f()));
        n += 1;
    }
    for c in u.get("seg_dist").unwrap().arr() {
        let p = pt2(c.get("in").unwrap());
        assert!(same_bits(seg_dist(p[0], p[1], p[2]), c.get("out").unwrap().f()));
        n += 1;
    }
    for c in u.get("spike").unwrap().arr() {
        let p = pt2(c.get("in").unwrap());
        assert_eq!(spike(p[0], p[1], p[2]), c.get("out").unwrap().b());
        n += 1;
    }
    for c in u.get("miter").unwrap().arr() {
        let p = pt2(c.get("in").unwrap());
        let m = miter(p[0], p[1], MITER_LIMIT);
        let w = c.get("out").unwrap().pt();
        assert!(same_bits(m.0, w.0) && same_bits(m.1, w.1));
        n += 1;
    }
    for c in u.get("edge_frame").unwrap().arr() {
        let p = pt2(c.get("in").unwrap());
        let (l, dir, nor) = edge_frame(p[0], p[1]);
        let o = c.get("out").unwrap().arr();
        assert!(same_bits(l, o[0].f()));
        assert!(ring_bits_eq(&[dir, nor], &[o[1].pt(), o[2].pt()]));
        n += 1;
    }
    assert!(n > 2000);
}

#[test]
fn ring_functions_match_python() {
    let d = load();
    let (mut cases, mut exact_clean, mut rotated_clean) = (0, 0, 0);
    for c in d.get("cases").unwrap().arr() {
        let name = c.get("name").unwrap().s();
        let ring = c.get("ring").unwrap().ring();
        cases += 1;
        assert!(same_bits(area(&ring), c.get("area").unwrap().f()), "{name} area");
        let want = c.get("clean").unwrap().opt_ring();
        let got = clean(&ring);
        // a repaired ring (shapely's make_valid / simplify) starts wherever GEOS starts it: compare as a cycle
        let repaired = name.starts_with("swapped") || name.starts_with("big") || name == "bowtie";
        match (&want, &got) {
            (None, None) => {}
            (Some(w), Some(g)) if !repaired => {
                assert!(ring_bits_eq(w, g), "{name} clean");
                exact_clean += 1;
            }
            (Some(w), Some(g)) => {
                assert!(cycle_dev(w, g) < TOL, "{name} clean (repaired): {} vs {} vertices", w.len(), g.len());
                rotated_clean += 1;
            }
            _ => panic!("{name}: clean {:?} vs {:?}", want.as_ref().map(|x| x.len()), got.as_ref().map(|x| x.len())),
        }
        // from here on both sides get Python's ring, so a repaired ring's start vertex does not leak in
        let Some(p) = want else { continue };
        let tris: Vec<(usize, usize, usize)> = c.get("spans").unwrap().get("triangulate").unwrap().arr().iter().map(|t| (t.arr()[0].f() as usize, t.arr()[1].f() as usize, t.arr()[2].f() as usize)).collect();
        assert_eq!(triangulate(&p), tris, "{name} triangulate");
        let b = c.get("box").unwrap();
        let (cc, u, hl, hw) = oriented_box(&p);
        assert!(ring_bits_eq(&[cc, u], &[b.get("c").unwrap().pt(), b.get("u").unwrap().pt()]), "{name} box");
        assert!(same_bits(hl, b.get("hl").unwrap().f()) && same_bits(hw, b.get("hw").unwrap().f()), "{name} box size");
        assert!(ring_bits_eq(&box_ring(cc, u, hl, hw), &b.get("ring").unwrap().ring()), "{name} box_ring");
        assert!(ring_bits_eq(&offset(&p, -0.8), &c.get("offset_in").unwrap().ring()), "{name} offset in");
        assert!(ring_bits_eq(&offset(&p, 1.5), &c.get("offset_out").unwrap().ring()), "{name} offset out");
        let n = p.len();
        for (i, l) in c.get("edge_frames").unwrap().arr().iter().enumerate() {
            assert!(same_bits(edge_frame(p[i], p[(i + 1) % n]).0, l.arr()[0].f()), "{name} edge_frame");
        }
        for (i, l) in c.get("seg_dist").unwrap().arr().iter().enumerate() {
            assert!(same_bits(seg_dist((cc.0 + 3.0, cc.1 - 2.0), p[i], p[(i + 1) % n]), l.f()), "{name} seg_dist");
        }
    }
    println!("{cases} cases; clean bit-identical {exact_clean}, as a cycle (repaired) {rotated_clean}");
    assert!(cases > 280 && exact_clean > 200 && rotated_clean > 50);
}

/// Smallest deviation over the rotations of `b` against `a`; infinity when the vertex counts differ.
fn cycle_dev(a: &[P], b: &[P]) -> f64 {
    if a.len() != b.len() {
        return f64::INFINITY;
    }
    (0..a.len()).map(|r| ring_dev(a, &(0..a.len()).map(|i| b[(i + r) % a.len()]).collect::<Vec<_>>())).fold(f64::INFINITY, f64::min)
}

/// shapely's polygons from the fixture, in shapely's order, closing point dropped.
fn polys(j: &J) -> Vec<Poly> {
    j.get("polys")
        .unwrap()
        .arr()
        .iter()
        .map(|p| {
            let open = |r: &J| {
                let mut v = r.ring();
                v.pop();
                v
            };
            Poly { ext: open(p.get("ext").unwrap()), holes: p.get("holes").unwrap().arr().iter().map(open).collect() }
        })
        .collect()
}

/// Compare the parts of a buffer; returns (parts, parts starting at the same vertex as GEOS).
fn same_parts(what: &str, name: &str, want: &[Poly], got: &[Poly]) -> (usize, usize) {
    assert_eq!(want.len(), got.len(), "{what} {name}: number of parts");
    let key = |p: &&Poly| p.area();
    let (mut w, mut g): (Vec<&Poly>, Vec<&Poly>) = (want.iter().collect(), got.iter().collect());
    w.sort_by(|a, b| key(a).partial_cmp(&key(b)).unwrap());
    g.sort_by(|a, b| key(a).partial_cmp(&key(b)).unwrap());
    let mut same_start = 0;
    for (a, b) in w.iter().zip(g.iter()) {
        assert!(cycle_dev(&a.ext, &b.ext) < TOL, "{what} {name}: {} vs {} vertices", a.ext.len(), b.ext.len());
        assert_eq!(a.holes.len(), b.holes.len(), "{what} {name}: holes");
        assert!((a.area() - b.area()).abs() < 1e-7, "{what} {name}: area");
        if ring_dev(&a.ext, &b.ext) < TOL {
            same_start += 1;
        }
    }
    (w.len(), same_start)
}

#[test]
fn shapely_replacements_match_geos() {
    let d = load();
    let (mut parts, mut starts) = (0, 0);
    let (mut empty, mut multi, mut contains_true, mut contains_false, mut rings_some, mut rings_none) = (0, 0, 0, 0, 0, 0);
    for c in d.get("cases").unwrap().arr() {
        let name = c.get("name").unwrap().s();
        let Some(p) = c.get("clean").unwrap().opt_ring() else { continue };
        // 2. the rooftop room and the boxes asked about
        let want = polys(c.get("room").unwrap());
        let room = rooftop_room(&p, PARAPET_T + 0.4);
        let (n, s) = same_parts("room", name, &want, &room);
        parts += n;
        starts += s;
        empty += room.is_empty() as usize;
        for tag in ["a", "c"] {
            let r = c.get(&format!("room_contains_{tag}"));
            if let Some(r) = r {
                let k = r.get("k").unwrap().ring();
                let got = contains_quad(&room, &k);
                assert_eq!(got, r.get("in").unwrap().b(), "{name} room.contains box {tag}");
                if got { contains_true += 1 } else { contains_false += 1 }
            }
        }
        // 3. the set-back ring
        let want = polys(c.get("setback").unwrap());
        let sb = inset(&p, SETBACK_M, 3.0);
        let (n, s) = same_parts("setback", name, &want, &sb);
        parts += n;
        starts += s;
        multi += (sb.len() > 1) as usize;
        let want = c.get("setback_ring").unwrap().opt_ring();
        let got = setback_ring(&p, SETBACK_M, SETBACK_MIN_M2);
        match (&want, &got) {
            (None, None) => rings_none += 1,
            (Some(w), Some(g)) => {
                assert!(cycle_dev(w, g) < TOL, "{name} setback_ring");
                rings_some += 1;
            }
            _ => panic!("{name}: setback_ring {:?} vs {:?}", want.as_ref().map(|x| x.len()), got.as_ref().map(|x| x.len())),
        }
    }
    println!("{parts} parts compared, {starts} start at the same vertex as GEOS; {empty} empty rooms, {multi} insets in two or more parts");
    println!("contains true {contains_true} false {contains_false}; setback rings {rings_some} / none {rings_none}");
    assert!(parts > 450 && starts * 10 >= parts * 9, "start vertex agreement fell below 90 %");
    assert!(empty >= 1 && multi >= 1 && contains_true > 50 && contains_false > 5 && rings_some > 100 && rings_none > 20);
}
