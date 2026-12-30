//! Whole buildings from the cells of a site. Walls name their owner in the
//! file. Roofs do not, so a roof triangle goes to the building whose outline
//! it stands on. That choice reads the same cells whatever a caller asks for.
//! So do the limits on work: each counts within one cell, in file order.
use crate::{
    site,
    store::{Site, CELL_M},
    Error::{self, *},
    Result,
};
use o3e_reader::{
    container,
    error::Code,
    facade::{emit::Out, expand_building, records, segments, shell, shell::Shell},
    fmath, geo2, names,
    tables::Tables,
    value::Value,
};
use std::{
    collections::{BTreeMap, BTreeSet, HashMap},
    rc::Rc,
};

/// Raise with every change of the output for the same bytes.
pub const RULES: u32 = 1;

const MAX_BUILDINGS: usize = 4096;
const MAX_VERTICES: usize = 1 << 20;
const MAX_EDGES: usize = 1024;
// Work of one cell: pairs of edges to close its outlines, edges tested to find
// the owners of its roofs, and openings against wall faces (see `work`). Dense
// rows of houses need less than a hundredth. What is over the limit is refused.
const CLOSE_WORK: usize = 1 << 24;
const OWNER_WORK: usize = 1 << 27;
const WALL_WORK: u64 = 1 << 28;
/// Bytes that one call may keep. A dense square kilometre needs less than half.
const MAX_KEPT: usize = 1 << 30;
const BASE_TOL_M: f64 = 0.005;
const CLOSURE_M: f64 = 0.01;
const MIN_AREA_M2: f64 = 4.;
const COVER: [f64; 2] = [0.97, 1.10];
const STEP_IN_M: f64 = 0.05;
/// A roof face no steeper than about 10 degrees is flat.
pub const FLAT_COS: f64 = 0.985;
// Share of the plan area that makes a roof flat, or a lean-to.
const MOST: f64 = 0.9;
const SAME_WAY_DEG: usize = 10;
// No part of a building may be further from its outline and its base.
const REACH_M: f64 = 5.;
const DEEP_M: f64 = 20.;
const HIGH_M: f64 = 200.;

type Point = [f64; 3];
type Key = (i32, i32);

#[derive(Clone, Debug, PartialEq)]
pub struct Building {
    pub cell: (i32, i32),
    /// Position in the object. Only `id` is stable between builds.
    pub row: u32,
    /// Feature class, source and key of the source record.
    pub id: [String; 3],
    /// Edges of closed rings, east and north of both ends, solid on the left.
    pub foot: Vec<[f64; 4]>,
    /// Ground floor of the record.
    pub z0: f64,
    /// Lowest corner of the walls.
    pub base_z: f64,
    /// Lowest and highest corner of the main roof, without chimneys and such.
    pub eave_z: f64,
    pub top_z: f64,
    pub floors: u32,
    pub area: f64,
    /// Largest gap that was closed between two wall ends.
    pub closure: f64,
    /// Plan area of the main roof per area of the outline.
    pub cover: f64,
    /// Nearly all of the main roof is level, at one height or at several.
    pub flat: bool,
    /// Where most of a roof that is not flat slopes down to, in degrees
    /// clockwise from north, and whether nearly all slopes go that way.
    pub down: Option<f64>,
    pub one_way: bool,
    pub wall: String,
    pub roof: String,
    /// Vertices of `full` and `plain`, 0 if refused.
    pub n_full: u32,
    pub n_plain: u32,
    /// `ring`, `area`, `roof`, `rules` or `caps`.
    pub refuse: Option<&'static str>,
}

/// One material of a building in level metres.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Part {
    pub name: String,
    pub p: Vec<[f64; 3]>,
    pub n: Vec<[f64; 3]>,
    pub uv: Vec<[f64; 2]>,
    pub t: Vec<[u32; 3]>,
}

/// Plan area of the roofs that belong to the listed cells, in square metres.
#[derive(Clone, Copy, Debug, Default)]
pub struct RoofArea {
    pub total: f64,
    pub unowned: f64,
    /// On more than one outline. The smallest one has it.
    pub double: f64,
}

struct Foot {
    edges: Vec<[f64; 4]>,
    /// One of its corners in the frame of the record.
    corner: Point,
    area: f64,
    closure: f64,
    lo: [f64; 2],
    hi: [f64; 2],
}

struct Facades {
    records: Value,
    materials: Value,
    ids: Vec<[String; 3]>,
    shells: Vec<Shell>,
    feet: Vec<Option<Foot>>,
    frame: Option<[f64; 16]>,
}

// One material of one cell. Coordinates are level metres.
struct Roof {
    cell: Key,
    name: String,
    main: bool,
    p: Vec<Point>,
    n: Option<Vec<Point>>,
    uv: Option<Vec<[f64; 2]>>,
    t: Vec<[u32; 3]>,
}

/// The decoded objects of one call.
pub struct Batch {
    tables: Tables,
    cells: BTreeSet<Key>,
    facades: BTreeMap<Key, Facades>,
    roofs: Vec<Roof>,
    /// Indices into `roofs` and its triangles, in file order.
    owned: BTreeMap<(Key, u32), Vec<(usize, usize)>>,
    area: RoofArea,
    skipped: BTreeMap<Key, Error>,
}

fn sub(a: Point, b: Point) -> Point {
    [a[0] - b[0], a[1] - b[1], a[2] - b[2]]
}
fn cross([a, b, c]: [Point; 3]) -> Point {
    let ([x, y, z], [u, v, w]) = (sub(b, a), sub(c, a));
    [y * w - z * v, z * u - x * w, x * v - y * u]
}
fn unit(v: Point) -> Point {
    let len = (v[0] * v[0] + v[1] * v[1] + v[2] * v[2]).sqrt();
    v.map(|x| x / len.max(1e-18))
}

// Level to glTF axes, the rigid placement, and back.
fn turn(frame: &Option<[f64; 16]>, [e, n, u]: Point) -> Point {
    let Some(m) = frame else { return [e, n, u] };
    let g = [e, u, -n];
    let row = |i: usize| m[i] * g[0] + m[4 + i] * g[1] + m[8 + i] * g[2];
    [row(0), -row(2), row(1)]
}
fn place(frame: &Option<[f64; 16]>, p: Point) -> Point {
    let [e, n, u] = turn(frame, p);
    match frame {
        Some(m) => [e + m[12], n - m[14], u + m[13]],
        None => p,
    }
}

fn slope(t: [Point; 3]) -> (f64, Point) {
    (plan_area(t).abs(), unit(cross(t)))
}

/// `flat`, `down` and `one_way` of a building from the plan area and the
/// normal of each roof face.
fn slopes(faces: &[(f64, Point)]) -> (bool, Option<f64>, bool) {
    let level = |n: &Point| n[2].abs() >= FLAT_COS;
    let all: f64 = faces.iter().map(|f| f.0).sum();
    let flat: f64 = faces.iter().filter(|(_, n)| level(n)).map(|f| f.0).sum();
    if flat >= MOST * all {
        return (true, None, false);
    }
    // One sum for each degree, then the best of all windows around one.
    let mut ways = [[0.; 3]; 360];
    for (area, [x, y, z]) in faces.iter().filter(|(_, n)| !level(n)) {
        let (x, y) = if *z < 0. { (-x, -y) } else { (*x, *y) };
        let degree = fmath::atan2(x, y).to_degrees().rem_euclid(360.);
        let len = fmath::hypot(x, y).max(1e-18);
        let way = &mut ways[degree as usize % 360];
        for (sum, v) in way.iter_mut().zip([1., x / len, y / len]) {
            *sum += area * v;
        }
    }
    let mut best = [0.; 3];
    for i in 0..360 {
        let mut sum = [0.; 3];
        for j in 0..=2 * SAME_WAY_DEG {
            for (sum, v) in sum.iter_mut().zip(ways[(i + j) % 360]) {
                *sum += v;
            }
        }
        // Of two slopes as good as equal the first, whatever the rounding.
        if sum[0] > 1.001 * best[0] {
            best = sum;
        }
    }
    let down = fmath::atan2(best[1], best[2]).to_degrees().rem_euclid(360.);
    (false, Some(down), best[0] >= MOST * (all - flat))
}

fn soup(raw: &[f64]) -> impl Iterator<Item = [Point; 3]> + '_ {
    raw.chunks_exact(9)
        .map(|t| [[t[0], t[1], t[2]], [t[3], t[4], t[5]], [t[6], t[7], t[8]]])
}
fn plan_area(t: [Point; 3]) -> f64 {
    0.5 * cross(t)[2]
}

// Join each end to the nearest free start, exact ones first, and return the
// largest gap. The rings are then closed whatever the gap was.
fn close(ends: &mut [[Point; 2]]) -> f64 {
    let starts: Vec<Point> = ends.iter().map(|e| e[0]).collect();
    let mut free = vec![true; ends.len()];
    let mut open = vec![true; ends.len()];
    let mut worst: f64 = 0.;
    for limit in [0., f64::INFINITY] {
        for (e, open) in ends.iter_mut().zip(&mut open).filter(|(_, open)| **open) {
            let mut best = (f64::INFINITY, None);
            for (i, s) in starts.iter().enumerate().filter(|&(i, _)| free[i]) {
                let d = fmath::hypot(s[0] - e[1][0], s[1] - e[1][1]);
                if d < best.0 {
                    best = (d, Some(i));
                }
            }
            if let (d, Some(i)) = best {
                if d <= limit {
                    (free[i], *open) = (false, false);
                    e[1] = starts[i];
                    worst = worst.max(d);
                }
            }
        }
    }
    worst
}

/// Outline at the lowest corner of a shell. A triangle with two corners down
/// there has one edge of it. One with three is a floor, which would cancel
/// the walls around it. `left` is what the cell may still use of CLOSE_WORK.
fn foot(shell: &Shell, frame: &Option<[f64; 16]>, left: &mut usize) -> Option<Foot> {
    let mut faces = Vec::new();
    for s in &shell.segs {
        faces.extend(soup(&s.src).map(|t| (t, s.n)));
    }
    for raw in [&shell.rest_wall, &shell.rest_roof] {
        faces.extend(soup(raw).map(|t| (t, [0., 0.])));
    }
    let corners = || faces.iter().flat_map(|(t, _)| t);
    if !corners().flatten().all(|x| x.abs() < 1e7) {
        return None;
    }
    let low = corners().fold(f64::INFINITY, |z, p| z.min(p[2]));
    let mut ends = Vec::new();
    for ([p, q, r], [x, y]) in &faces {
        let [a, b] = match [p, q, r].map(|c| c[2] <= low + BASE_TOL_M) {
            [true, true, false] => [*p, *q],
            [false, true, true] => [*q, *r],
            [true, false, true] => [*r, *p],
            _ => continue,
        };
        // Left to right as seen from outside, however the triangle is wound.
        let back = (b[1] - a[1]) * x - (b[0] - a[0]) * y < 0.;
        ends.push(if back { [b, a] } else { [a, b] });
    }
    if ends.is_empty() || ends.len() > MAX_EDGES {
        return None;
    }
    *left = left.checked_sub(ends.len() * ends.len())?;
    let corner = ends[0][0];
    let closure = close(&mut ends);
    let edges: Vec<[f64; 4]> = ends
        .into_iter()
        .map(|e| {
            let [a, b] = e.map(|p| place(frame, p));
            [a[0], a[1], b[0], b[1]]
        })
        .collect();
    let (mut lo, mut hi) = ([f64::INFINITY; 2], [f64::NEG_INFINITY; 2]);
    let mut area = 0.;
    let [x, y, ..] = edges[0];
    for e in &edges {
        for i in 0..2 {
            lo[i] = lo[i].min(e[i]);
            hi[i] = hi[i].max(e[i]);
        }
        area += 0.5 * ((e[0] - x) * (e[3] - y) - (e[2] - x) * (e[1] - y));
    }
    Some(Foot {
        edges,
        corner,
        area,
        closure,
        lo,
        hi,
    })
}

impl Foot {
    fn may_contain(&self, at: [f64; 2]) -> bool {
        (0..2).all(|i| self.lo[i] <= at[i] && at[i] <= self.hi[i])
    }
    fn contains(&self, at: [f64; 2]) -> bool {
        if !self.may_contain(at) {
            return false;
        }
        let [x, y] = at;
        let mut odd = false;
        for [a, b, c, d] in &self.edges {
            if (*b > y) != (*d > y) && x < (c - a) * (y - b) / (d - b) + a {
                odd = !odd;
            }
        }
        odd
    }
}

/// The place that decides who owns a roof triangle. The sides of a parapet or
/// a chimney are flush with the outline, give or take the grid, so step in.
fn stands_on(t: [Point; 3]) -> [f64; 2] {
    let n = unit(cross(t));
    [0, 1].map(|k| (t[0][k] + t[1][k] + t[2][k]) / 3. - STEP_IN_M * n[k])
}

/// Id, cell and row.
type Owner<'a> = (&'a [String; 3], Key, u32);

/// Of the outlines a roof triangle stands on the smallest and their number,
/// for all triangles of one cell. The outline inside another one is a building
/// of its own. None if that is too much work.
fn owners<'a>(
    roofs: &[Roof],
    feet: &[(Owner<'a>, &Foot)],
) -> Option<Vec<(Option<Owner<'a>>, u32)>> {
    let mut out = Vec::new();
    let mut left = OWNER_WORK;
    for roof in roofs {
        for t in &roof.t {
            let at = stands_on(t.map(|v| roof.p[v as usize]));
            left = left.checked_sub(feet.len())?;
            let mut best: Option<&(Owner, &Foot)> = None;
            let mut count = 0;
            for new in feet.iter().filter(|(_, foot)| foot.may_contain(at)) {
                left = left.checked_sub(new.1.edges.len())?;
                if new.1.contains(at) {
                    count += 1;
                    // The same size goes to the lowest id, so that no loading
                    // order can change an owner.
                    let order = |b: &&(Owner, &Foot)| {
                        let size = new.1.area.abs().total_cmp(&b.1.area.abs());
                        size.then_with(|| new.0.cmp(&b.0)).is_lt()
                    };
                    if best.as_ref().map_or(true, order) {
                        best = Some(new);
                    }
                }
            }
            out.push((best.map(|b| b.0), count));
        }
    }
    Some(out)
}

/// Whether a merged material is a roof, and if so the main one. The names
/// are those of the compiler (facade.py, roof_colour.py, roof_elements.py).
fn main_roof(name: &str) -> Option<bool> {
    let name = name.strip_prefix("o3e_v_")?;
    if name.starts_with("facade_generic_roof") || name.starts_with("rc_") {
        return Some(true);
    }
    let kind = name.strip_prefix("roof_")?;
    ["brick", "stone", "metal", "slate", "render"]
        .iter()
        .any(|k| kind.starts_with(k))
        .then_some(false)
}

fn around(site: &Site, cells: &BTreeSet<Key>) -> BTreeSet<Key> {
    let mut out = BTreeSet::new();
    for &(x, y) in cells {
        for i in -1..=1 {
            for j in -1..=1 {
                out.insert((x.saturating_add(i), y.saturating_add(j)));
            }
        }
    }
    out.retain(|k| site.cells.contains_key(k));
    out
}

fn identities(payload: Option<&[u8]>, count: usize) -> Vec<[String; 3]> {
    let read = || -> Option<Vec<[String; 3]>> {
        let doc = records::ids(payload?).ok()?;
        let rows = doc.list().ok()?;
        let row = |v: &Value| -> Option<[String; 3]> {
            let [a, b, c] = v.list().ok()? else {
                return None;
            };
            let text = |v: &Value| v.str().ok().map(str::to_owned);
            Some([text(a)?, text(b)?, text(c)?])
        };
        rows.iter().map(row).collect()
    };
    // Damaged identity never hides geometry. It only matches nothing.
    let none = || ["building".to_owned(), String::new(), String::new()];
    read()
        .filter(|rows| rows.len() == count)
        .unwrap_or_else(|| vec![none(); count])
}

/// Facades and roofs of one cell and about how many bytes they take. Without
/// `whole` only the outlines and ids are kept.
fn decode(
    site: &Site,
    key: Key,
    whole: bool,
    with_roofs: bool,
) -> Result<(Option<Facades>, Vec<Roof>, usize)> {
    let cell = &site.cells[&key];
    let bytes = site.raw(cell)?;
    let object = container::read(&bytes, &cell.root)?;
    let mut parts: [Option<&[u8]>; 5] = [None; 5];
    let mut ids = None;
    for c in &object.chunks {
        if (c.level, c.x, c.y) != (2, key.0, key.1) {
            return Err(Core(Code::ChunkKey));
        }
        let slot = match &c.tag {
            b"FACD" => 0,
            b"BSHL" => 1,
            b"FMAT" => 2,
            b"GEO2" => 3,
            b"GMAT" => 4,
            b"IDS " => {
                ids = c.payload;
                continue;
            }
            b"HGRD" => return Err(Integrity("classes")),
            b"GEOM" => return Err(Core(Code::Legacy)),
            _ => continue,
        };
        if c.flags == 0 {
            return Err(Core(Code::ChunkFlags));
        }
        parts[slot] = c.payload;
    }
    let [facd, bshl, fmat, geometry, gmat] = parts;
    if [facd, bshl, fmat].map(|p| p.is_some()) != [cell.origin.is_some(); 3]
        || [geometry, gmat].map(|p| p.is_some()) != [cell.geo; 2]
    {
        return Err(Integrity("classes"));
    }

    let mut kept = 0;
    let mut facades = None;
    if let (Some(facd), Some(bshl), Some(fmat)) = (facd, bshl, fmat) {
        let records = records::facd(facd)?;
        let layouts = records.field("layouts")?.list()?;
        if layouts.len() > MAX_BUILDINGS {
            return Err(Core(Code::Budget));
        }
        let shells = shell::decode(bshl, layouts)?;
        let mut left = CLOSE_WORK;
        let feet = shells.iter().map(|s| foot(s, &cell.frame, &mut left));
        let mut f = Facades {
            materials: records::fmat(fmat, layouts.len())?,
            ids: identities(ids, layouts.len()),
            feet: feet.collect(),
            shells,
            records,
            frame: cell.frame,
        };
        if whole {
            // A value takes at least one byte in the file and 24 here.
            kept += 32 * (facd.len() + fmat.len());
            for s in &f.shells {
                let rest = s.rest_wall.len() + s.rest_roof.len();
                kept += 8 * (rest + s.segs.iter().map(|s| s.src.len()).sum::<usize>());
            }
        } else {
            (f.shells, f.records, f.materials) = (Vec::new(), Value::Null, Value::Null);
        }
        facades = Some(f);
    }

    let mut roofs = Vec::new();
    if let (true, Some(geometry), Some(gmat)) = (with_roofs, geometry, gmat) {
        let geometry = geo2::decode(geometry)?;
        let names = names::decode(gmat)?;
        if names.len() != geometry.meshes.len() {
            return Err(Core(Code::MeshNames));
        }
        let scale = geometry.q_um as f64 / 1e6;
        let units = geometry.uv_units.max(1) as f64;
        let (east, north) = (f64::from(key.0) * CELL_M, f64::from(key.1) * CELL_M);
        for (name, m) in names.into_iter().zip(geometry.meshes) {
            let Some(main) = main_roof(&name) else {
                continue;
            };
            kept += 64 * m.p.len() + 12 * m.t.len();
            let p = m.p.iter();
            roofs.push(Roof {
                cell: key,
                name,
                main,
                p: p.map(|[x, y, z]| [x * scale + east, y * scale + north, z * scale])
                    .collect(),
                n: m.n.map(|n| n.into_iter().map(unit).collect()),
                uv: m
                    .uv
                    .map(|uv| uv.iter().map(|t| t.map(|x| x / units)).collect()),
                t: m.t,
            });
        }
    }
    Ok((facades, roofs, kept))
}

fn copy(v: &Value) -> Value {
    match v {
        Value::Null => Value::Null,
        Value::Bool(b) => Value::Bool(*b),
        Value::Num(x) => Value::Num(*x),
        Value::Str(s) => Value::Str(s.clone()),
        Value::List(a) => Value::List(a.iter().map(copy).collect()),
        Value::Dict(d) => Value::Dict(d.clone()),
    }
}
fn dict(fields: Vec<(&str, Value)>) -> Value {
    let fields = fields.into_iter().map(|(k, v)| (Rc::from(k), v));
    Value::Dict(fields.collect())
}

/// The same record with every element as one flat picture in front of an
/// uncut wall. The reader's own band rule draws it on the right wall.
fn flat_record(tables: &Value, layout: &Value, shell: &Shell) -> Result<Value> {
    let constants = tables.field("const")?;
    let openings = constants.field("OPENINGS")?.list()?;
    let cosine = constants.field("MATCH_COS")?.num()?;
    let tolerance = constants.field("PLANE_TOL")?.num()?;
    let atlas = tables.field("cells")?;
    let segs = segments::make_segments(&shell.segs)?;
    let mut walls = Vec::new();
    for w in layout.field("walls")?.list()? {
        let plane = w.field("plane")?;
        let [x, y] = plane.field("n")?.pair()?;
        let d = plane.field("d")?.num()?;
        let mut elements = Vec::new();
        for e in w.field("elements")?.list()? {
            let mut cell = None;
            for key in ["glass", "material"] {
                if let (None, Some(Value::Str(s))) = (&cell, e.get(key)?) {
                    cell = atlas.get(s)?.map(|_| s.clone());
                }
            }
            let Some(cell) = cell else { continue };
            let kind = e.field("type")?.str()?;
            let opening = openings.iter().any(|v| v.str() == Ok(kind));
            if opening || kind == "oriel" {
                // The full form leaves out what does not fit on its wall.
                let [a, b] = e.field("u")?.pair()?;
                let [c, d1] = e.field("v")?.pair()?;
                let rect = [a + 1e-3, b - 1e-3, c + 1e-3, d1 - 1e-3];
                let fits = segs.iter().any(|s| {
                    x * s.n[0] + y * s.n[1] > cosine
                        && (d - s.d).abs() < tolerance
                        && s.region.rect_inside(rect)
                });
                if !fits {
                    continue;
                }
            }
            elements.push(dict(vec![
                ("type", Value::Str("band".into())),
                ("u", copy(e.field("u")?)),
                ("v", copy(e.field("v")?)),
                // Awnings and signs lie over openings.
                ("depth", Value::Num(if opening { 0.02 } else { 0.03 })),
                ("material", Value::Str(cell)),
                ("faces", Value::Str("f".into())),
            ]));
        }
        walls.push(dict(vec![
            ("plane", copy(plane)),
            ("u", copy(w.field("u")?)),
            ("spans", copy(w.get("spans")?.unwrap_or(&Value::Null))),
            ("elements", Value::List(elements)),
        ]));
    }
    let zones = layout.get("wall_zones")?.unwrap_or(&Value::Null);
    Ok(dict(vec![
        ("wall_material", copy(layout.field("wall_material")?)),
        ("wall_zones", copy(zones)),
        ("walls", Value::List(walls)),
    ]))
}

/// About how many steps the reader takes for the walls of a building: it cuts
/// the faces of a wall along all openings on it, once for each of them. In each
/// band between two cuts it may also look at every face for every other one.
fn work(tables: &Value, layout: &Value, shell: &Shell) -> Result<u64> {
    let segs = shell.segs.len() as u64;
    let mut sum = segs.saturating_mul(segs).saturating_mul(16);
    if sum > WALL_WORK {
        return Ok(sum);
    }
    let constants = tables.field("const")?;
    let cosine = constants.field("MATCH_COS")?.num()?;
    let tolerance = constants.field("PLANE_TOL")?.num()?;
    let len = |v: Option<&Value>| Value::list_or_empty(v).map(|a| a.len() as u64);
    let mut walls = Vec::new();
    for w in layout.field("walls")?.list()? {
        let plane = w.field("plane")?;
        let count = len(w.get("elements")?)? + len(w.get("spans")?)?;
        walls.push((plane.field("n")?.pair()?, plane.field("d")?.num()?, count));
    }
    let zones = len(layout.get("wall_zones")?)?;
    for s in &shell.segs {
        let on = walls.iter().filter(|([x, y], d, _)| {
            x * s.n[0] + y * s.n[1] > cosine && (d - s.d).abs() < tolerance
        });
        let cuts = 1 + zones + on.map(|w| w.2).sum::<u64>();
        let faces = s.src.len() as u64 / 9;
        let each = cuts.saturating_mul(faces);
        sum = sum.saturating_add(each.saturating_mul(cuts.max(faces)));
    }
    Ok(sum)
}

/// A building whose record cannot be read.
fn blank(cell: Key, f: &Facades, row: usize) -> Building {
    Building {
        cell,
        row: row as u32,
        id: f.ids[row].clone(),
        foot: Vec::new(),
        z0: 0.,
        base_z: 0.,
        eave_z: 0.,
        top_z: 0.,
        floors: 1,
        area: 0.,
        closure: 0.,
        cover: 0.,
        flat: false,
        down: None,
        one_way: false,
        wall: String::new(),
        roof: String::new(),
        n_full: 0,
        n_plain: 0,
        refuse: Some("rules"),
    }
}

fn vertices(parts: &[Part]) -> usize {
    parts.iter().map(|p| p.p.len()).sum()
}

fn in_reach(b: &Building, parts: &[Part]) -> bool {
    let mut span = [[f64::INFINITY; 2], [f64::NEG_INFINITY; 2]];
    for [x, y, ..] in &b.foot {
        span[0] = [span[0][0].min(*x), span[0][1].min(*y)];
        span[1] = [span[1][0].max(*x), span[1][1].max(*y)];
    }
    parts.iter().flat_map(|p| &p.p).all(|p| {
        (0..2).all(|i| span[0][i] - REACH_M <= p[i] && p[i] <= span[1][i] + REACH_M)
            && (b.base_z - DEEP_M..=b.base_z + HIGH_M).contains(&p[2])
    })
}

impl Batch {
    /// Decode the listed cells and what surrounds them: roofs one cell out,
    /// and the outlines that compete for those roofs two cells out. Fails
    /// only if bytes are missing or the cells hold too much for one call.
    /// Bytes that cannot be decoded are skipped.
    pub fn load(site: &Site, cells: &[(i32, i32)]) -> Result<Batch> {
        Self::load_within(site, cells, MAX_KEPT)
    }

    fn load_within(site: &Site, cells: &[(i32, i32)], mut left: usize) -> Result<Batch> {
        let cells: BTreeSet<Key> = cells.iter().copied().collect();
        if !cells.iter().all(|k| site.cells.contains_key(k)) {
            return Err(Integrity("missing-tile"));
        }
        let mut tables = Tables::default();
        tables.load(&site.tables, &site::hash(&site.tables_sha256)?)?;
        let mut batch = Batch {
            tables,
            facades: BTreeMap::new(),
            roofs: Vec::new(),
            owned: BTreeMap::new(),
            area: RoofArea::default(),
            skipped: BTreeMap::new(),
            cells,
        };
        let near = around(site, &batch.cells);
        for key in around(site, &near) {
            let with_roofs = near.contains(&key);
            if !with_roofs && site.cells[&key].origin.is_none() {
                continue;
            }
            match decode(site, key, batch.cells.contains(&key), with_roofs) {
                Ok((facades, roofs, kept)) => {
                    left = left.checked_sub(kept).ok_or(Unsupported("memory"))?;
                    batch.facades.extend(facades.map(|f| (key, f)));
                    batch.roofs.extend(roofs);
                }
                Err(e) if e.transient() => return Err(e),
                Err(e) => {
                    batch.skipped.insert(key, e);
                }
            }
        }
        batch.assign();
        Ok(batch)
    }

    fn assign(&mut self) {
        let mut feet = Vec::new();
        for (key, f) in &self.facades {
            for ((row, id), foot) in (0..).zip(&f.ids).zip(&f.feet) {
                if let Some(foot) = foot.as_ref().filter(|f| f.closure <= CLOSURE_M) {
                    feet.push(((id, *key, row), foot));
                }
            }
        }
        let mut first = 0;
        for roofs in self.roofs.chunk_by(|a, b| a.cell == b.cell) {
            let (x, y) = roofs[0].cell;
            let near = |(i, j): Key| i.abs_diff(x) <= 1 && j.abs_diff(y) <= 1;
            let feet: Vec<_> = feet.iter().filter(|(o, _)| near(o.1)).copied().collect();
            // The outlines around a cell do not depend on the call, nor does this.
            let mut owners = owners(roofs, &feet).unwrap_or_default().into_iter();
            for (r, roof) in (first..).zip(roofs) {
                for (i, t) in roof.t.iter().enumerate() {
                    let (owner, count) = owners.next().unwrap_or((None, 0));
                    if self.cells.contains(&roof.cell) {
                        let area = plan_area(t.map(|v| roof.p[v as usize])).abs();
                        self.area.total += area;
                        match count {
                            0 => self.area.unowned += area,
                            1 => {}
                            _ => self.area.double += area,
                        }
                    }
                    if let Some((_, key, row)) = owner {
                        self.owned.entry((key, row)).or_default().push((r, i));
                    }
                }
            }
            first += roofs.len();
        }
    }

    pub fn roof_area(&self) -> RoofArea {
        self.area
    }

    /// Cells in reach whose bytes are as pinned but cannot be decoded.
    pub fn skipped(&self) -> &BTreeMap<(i32, i32), Error> {
        &self.skipped
    }

    /// Every building of the listed cells, sorted by cell and row. Refused
    /// ones have a reason.
    pub fn list(&self) -> Result<Vec<Building>> {
        let mut out = Vec::new();
        for (&key, f) in self.facades.iter().filter(|(k, _)| self.cells.contains(k)) {
            let first = out.len();
            let mut total = 0;
            let mut left = WALL_WORK;
            for row in 0..f.shells.len() {
                // A bad record costs its own building only.
                let mut b = match self.measure(key, f, row) {
                    Err(e) if !e.transient() => blank(key, f, row),
                    b => b?,
                };
                if b.refuse.is_none() {
                    b.refuse = self.afford(f, row, &mut left);
                }
                if b.refuse.is_none() && total <= MAX_VERTICES {
                    match self.full(&b).and_then(|full| Ok((full, self.plain(&b)?))) {
                        Ok((full, plain)) if in_reach(&b, &full) && in_reach(&b, &plain) => {
                            b.n_full = vertices(&full) as u32;
                            b.n_plain = vertices(&plain) as u32;
                            total += vertices(&full);
                        }
                        Ok(_) => b.refuse = Some("caps"),
                        Err(e) if e.transient() => return Err(e),
                        Err(_) => b.refuse = Some("rules"),
                    }
                }
                out.push(b);
            }
            // The tile-wide limit of the reader, which is not applied to
            // buildings that are expanded one by one.
            if total > MAX_VERTICES {
                for b in out[first..].iter_mut().filter(|b| b.refuse.is_none()) {
                    b.refuse = Some("caps");
                    (b.n_full, b.n_plain) = (0, 0);
                }
            }
        }
        Ok(out)
    }

    /// Take the work of a building from what its cell has left, or refuse it.
    fn afford(&self, f: &Facades, row: usize, left: &mut u64) -> Option<&'static str> {
        let count = || -> Result<u64> {
            let layout = &f.records.field("layouts")?.list()?[row];
            work(self.tables()?, layout, &f.shells[row])
        };
        let Ok(work) = count() else {
            return Some("rules");
        };
        let Some(rest) = left.checked_sub(work) else {
            return Some("caps");
        };
        *left = rest;
        None
    }

    fn measure(&self, key: Key, f: &Facades, row: usize) -> Result<Building> {
        let layout = &f.records.field("layouts")?.list()?[row];
        let shell = &f.shells[row];
        let mut out = Out::new(
            self.tables()?,
            &f.materials.field("b")?.list()?[row],
            [1.; 2],
        )?;
        let wall = format!(
            "{}{}",
            out.constant("WALL_PREFIX")?,
            layout.field("wall_material")?.str()?
        );
        // The names after the site's own choice of materials, as drawn.
        let steep = out.constant("MAT_ROOF")?.to_owned();
        let [wall, steep] = [wall, steep].map(|name| -> Result<String> {
            let slot = out.get(&name)?;
            let drawn = out.materials().nth(slot).map(|m| m.name.clone());
            Ok(drawn.unwrap_or_default())
        });
        let (wall, steep) = (wall?, steep?);

        let floors = layout.field("floors")?;
        let mut z0 = floors.field("z0")?.num()?;
        let upper = floors.get("upper")?.map(Value::num).transpose()?;
        let mut b = Building {
            z0,
            base_z: z0,
            eave_z: z0,
            top_z: z0,
            floors: 1 + upper.unwrap_or(0.).clamp(0., 1000.) as u32,
            wall,
            refuse: Some("ring"),
            ..blank(key, f, row)
        };
        let Some(foot) = &f.feet[row] else {
            return Ok(b);
        };
        let [x, y, z] = foot.corner;
        z0 = place(&f.frame, [x, y, z0])[2];
        b.z0 = z0;
        b.base_z = place(&f.frame, [x, y, z])[2];
        b.foot = foot.edges.clone();
        b.area = foot.area;
        b.closure = foot.closure;

        let mut names: BTreeMap<&str, f64> = BTreeMap::new();
        let (mut low, mut high) = (f64::INFINITY, f64::NEG_INFINITY);
        let mut faces = Vec::new();
        let mut add = |name, t: [Point; 3]| {
            faces.push(slope(t));
            *names.entry(name).or_default() += plan_area(t);
            for p in t {
                low = low.min(p[2]);
                high = high.max(p[2]);
            }
        };
        let own = self.owned.get(&(key, row as u32));
        for &(r, i) in own.into_iter().flatten() {
            let roof = &self.roofs[r];
            if roof.main {
                add(&roof.name, roof.t[i].map(|v| roof.p[v as usize]));
            }
        }
        for t in soup(&shell.rest_roof) {
            add(&steep, t.map(|p| place(&f.frame, p)));
        }
        let covered: f64 = names.values().sum();
        let mut widest = f64::NEG_INFINITY;
        for (name, area) in names {
            if area > widest {
                widest = area;
                b.roof = name.to_owned();
            }
        }
        if low <= high {
            (b.eave_z, b.top_z) = (low, high);
            (b.flat, b.down, b.one_way) = slopes(&faces);
        }
        if foot.closure > CLOSURE_M {
            return Ok(b);
        }
        b.refuse = Some("area");
        if foot.area < MIN_AREA_M2 {
            return Ok(b);
        }
        b.cover = covered / foot.area;
        b.refuse = (!(COVER[0]..=COVER[1]).contains(&b.cover)).then_some("roof");
        Ok(b)
    }

    fn tables(&self) -> Result<&Value> {
        self.tables.get().ok_or(Core(Code::NoTables))
    }

    /// The building as the site draws it.
    pub fn full(&self, b: &Building) -> Result<Vec<Part>> {
        self.shape(b, false)
    }

    /// Walls, roof and one flat picture for each window, door and band.
    pub fn plain(&self, b: &Building) -> Result<Vec<Part>> {
        self.shape(b, true)
    }

    fn shape(&self, b: &Building, plain: bool) -> Result<Vec<Part>> {
        let row = b.row as usize;
        let f = self
            .facades
            .get(&b.cell)
            .filter(|f| self.cells.contains(&b.cell) && row < f.shells.len())
            .ok_or(Integrity("missing-building"))?;
        let tables = self.tables()?;
        let shell = &f.shells[row];
        let mut layout = &f.records.field("layouts")?.list()?[row];
        let flat;
        if plain {
            flat = flat_record(tables, layout, shell)?;
            layout = &flat;
        }
        let lib = f.materials.field("lib")?;
        let materials = &f.materials.field("b")?.list()?[row];
        let repeat = lib.field("stone_repeat")?.pair()?;
        let (out, _) = expand_building(tables, layout, shell, materials, repeat)?;
        let mut parts: Vec<Part> = Vec::new();
        for m in out.materials().filter(|m| !m.vertices.is_empty()) {
            if m.name.len() > 255 {
                return Err(Core(Code::RawInput));
            }
            let scale = lib.field("uv_scale")?.get(&m.name)?;
            let [su, sv] = scale.map_or(Ok([1.; 2]), Value::pair)?;
            let v = &m.vertices;
            parts.push(Part {
                name: m.name.clone(),
                p: v.iter().map(|v| place(&f.frame, v.p)).collect(),
                n: v.iter().map(|v| turn(&f.frame, v.n)).collect(),
                uv: v.iter().map(|v| [v.uv[0] * su, v.uv[1] * sv]).collect(),
                t: m.indices
                    .chunks_exact(3)
                    .map(|t| [t[0], t[1], t[2]])
                    .collect(),
            });
        }

        let own = self.owned.get(&(b.cell, b.row));
        let mut seen: HashMap<(usize, u32), u32> = HashMap::new();
        for &(r, i) in own.into_iter().flatten() {
            let roof = &self.roofs[r];
            let slot = parts.iter().position(|p| p.name == roof.name);
            let slot = slot.unwrap_or_else(|| {
                parts.push(Part {
                    name: roof.name.clone(),
                    ..Part::default()
                });
                parts.len() - 1
            });
            let part = &mut parts[slot];
            let face = unit(cross(roof.t[i].map(|v| roof.p[v as usize])));
            part.t.push(roof.t[i].map(|v| {
                *seen.entry((r, v)).or_insert_with(|| {
                    let k = v as usize;
                    part.p.push(roof.p[k]);
                    part.n.push(roof.n.as_ref().map_or(face, |n| n[k]));
                    part.uv.push(roof.uv.as_ref().map_or([0.; 2], |uv| uv[k]));
                    part.p.len() as u32 - 1
                })
            }));
        }
        if vertices(&parts) > MAX_VERTICES {
            return Err(Core(Code::Budget));
        }
        let finite = |p: &Part| {
            let points = p.p.iter().chain(&p.n).flatten();
            points.chain(p.uv.iter().flatten()).all(|x| x.is_finite())
        };
        if !parts.iter().all(finite) {
            return Err(Core(Code::NonFinite));
        }
        Ok(parts)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{env, path::Path};

    fn outline(shell: &Shell) -> Option<Foot> {
        foot(shell, &None, &mut CLOSE_WORK.clone())
    }

    fn wall(a: [f64; 2], b: [f64; 2]) -> shell::Segment {
        let len = fmath::hypot(b[0] - a[0], b[1] - a[1]);
        let n = [(b[1] - a[1]) / len, (a[0] - b[0]) / len];
        let corner = |p: [f64; 2], z: f64| [p[0], p[1], z];
        let [p, q, r, s] = [corner(a, 1.), corner(b, 1.), corner(b, 7.), corner(a, 7.)];
        shell::Segment {
            n,
            d: a[0] * n[0] + a[1] * n[1],
            src: [p, q, r, p, r, s].concat(),
        }
    }

    // Ten by eight metres. Every wall starts `gap` after the last one ended.
    fn shell(gap: f64) -> Shell {
        Shell {
            segs: vec![
                wall([gap, 0.], [10., 0.]),
                wall([10., gap], [10., 8.]),
                wall([10. - gap, 8.], [0., 8.]),
                wall([0., 8. - gap], [0., 0.]),
            ],
            rest_wall: Vec::new(),
            rest_roof: Vec::new(),
        }
    }

    #[test]
    fn rings_close_over_the_grid_but_not_over_a_missing_wall() {
        let f = outline(&shell(0.006)).unwrap();
        assert!((f.closure - 0.006).abs() < 1e-9 && (f.area - 80.).abs() < 0.2);
        // Level with the gap, where a ray would pass between the walls.
        for [x, y] in [[1., 0.001], [1., 0.003], [1., 0.005], [5., 4.], [9., 7.997]] {
            assert!(f.contains([x, y]) && !f.contains([-1., y]) && !f.contains([11., y]));
        }
        assert!(outline(&shell(0.011)).unwrap().closure > CLOSURE_M);
        // Two opposite walls leave no net gap, one leaves no area either.
        for missing in [&[0][..], &[0, 2], &[0, 1, 2]] {
            let mut s = shell(0.);
            let mut i = 0..;
            s.segs.retain(|_| !missing.contains(&i.next().unwrap()));
            assert!(outline(&s).unwrap().closure > CLOSURE_M);
        }
        for x in [f64::NAN, f64::INFINITY, 1e300] {
            let mut s = shell(0.);
            s.segs[0].src[4] = x;
            assert!(outline(&s).is_none());
        }
    }

    #[test]
    fn rings_ignore_winding_and_floors() {
        let mut s = shell(0.);
        for w in &mut s.segs {
            for t in w.src.chunks_exact_mut(9) {
                t.rotate_left(3);
                t[..6].rotate_left(3);
            }
        }
        // A floor in two triangles, seen from below.
        s.rest_wall = [
            [0., 0.],
            [10., 8.],
            [10., 0.],
            [0., 0.],
            [0., 8.],
            [10., 8.],
        ]
        .iter()
        .flat_map(|p| [p[0], p[1], 1.])
        .collect();
        let f = outline(&s).unwrap();
        assert_eq!((f.edges.len(), f.closure, f.area), (4, 0., 80.));
        assert!(f.contains([5., 4.]));
    }

    #[test]
    fn flush_sides_belong_to_the_house_behind_them() {
        let f = outline(&shell(0.)).unwrap();
        // One triangle on each side of a parapet, a grid step outside.
        let (lo, x1, y1) = (-0.001, 10.001, 8.001);
        for (a, b) in [
            ([lo, lo], [x1, lo]),
            ([x1, lo], [x1, y1]),
            ([x1, y1], [lo, y1]),
            ([lo, y1], [lo, lo]),
        ] {
            let side = [[a[0], a[1], 9.], [b[0], b[1], 9.], [b[0], b[1], 10.]];
            assert!(f.contains(stands_on(side)), "{a:?}");
        }
        assert!(f.contains(stands_on([[1., 1., 9.], [2., 1., 9.], [1., 2., 9.]])));
    }

    #[test]
    fn placement_turns_in_gltf_axes() {
        // A quarter turn about up, east to north, then 100 east, 7 up, 50 north.
        let m = [
            0., 0., -1., 0., 0., 1., 0., 0., 1., 0., 0., 0., 100., 7., -50., 1.,
        ];
        assert_eq!(place(&Some(m), [1., 0., 2.]), [100., 51., 9.]);
        assert_eq!(turn(&Some(m), [0., 1., 0.]), [-1., 0., 0.]);
        assert_eq!(place(&None, [1., 2., 3.]), [1., 2., 3.]);
    }

    #[test]
    fn roof_names() {
        for (name, main) in [
            ("o3e_v_facade_generic_roof", Some(true)),
            ("o3e_v_facade_generic_roof_dark", Some(true)),
            ("o3e_v_rc_a08050", Some(true)),
            ("o3e_v_roof_brick", Some(false)),
            ("o3e_v_roof_render", Some(false)),
            ("o3e_v_roof_garden", None),
            ("o3e_v_road_surface_asphalt", None),
            ("o3e_v_pav_roof_metal", None),
            ("o3e_web_base_massing_roof", None),
        ] {
            assert_eq!(main_roof(name), main, "{name}");
        }
    }

    // A wall-less outline and a level sheet of `n` equal triangles over a box.
    fn boxed([x0, y0, x1, y1]: [f64; 4]) -> Foot {
        let edges = vec![
            [x0, y0, x1, y0],
            [x1, y0, x1, y1],
            [x1, y1, x0, y1],
            [x0, y1, x0, y0],
        ];
        Foot {
            edges,
            corner: [x0, y0, 0.],
            area: (x1 - x0) * (y1 - y0),
            closure: 0.,
            lo: [x0, y0],
            hi: [x1, y1],
        }
    }
    fn sheet(cell: Key, [x0, y0, x1, y1]: [f64; 4], z: f64, n: usize) -> Roof {
        Roof {
            cell,
            name: "o3e_v_facade_generic_roof".into(),
            main: true,
            p: vec![[x0, y0, z], [x1, y0, z], [x1, y1, z], [x0, y1, z]],
            n: None,
            uv: None,
            t: [[0, 1, 2], [0, 2, 3]].repeat(n),
        }
    }
    fn batch(cells: Vec<(Key, Vec<(&str, Foot)>)>, roofs: Vec<Roof>) -> Batch {
        let facades = cells.into_iter().map(|(key, rows)| {
            let id = |name: &str| ["building", "x", name].map(str::to_owned);
            let f = Facades {
                records: Value::Null,
                materials: Value::Null,
                ids: rows.iter().map(|r| id(r.0)).collect(),
                shells: Vec::new(),
                feet: rows.into_iter().map(|r| Some(r.1)).collect(),
                frame: None,
            };
            (key, f)
        });
        let mut batch = Batch {
            tables: Tables::default(),
            facades: facades.collect(),
            cells: BTreeSet::new(),
            roofs,
            owned: BTreeMap::new(),
            area: RoofArea::default(),
            skipped: BTreeMap::new(),
        };
        batch.cells = batch.facades.keys().copied().collect();
        batch.assign();
        batch
    }

    #[test]
    fn a_house_in_the_outline_of_another_keeps_its_roof() {
        let (big, small) = ([0., 0., 30., 24.], [10., 8., 16., 14.]);
        let key = (0, 0);
        for ids in [["a", "b"], ["b", "a"]] {
            let feet = vec![(ids[0], boxed(big)), (ids[1], boxed(small))];
            // The roof of the podium leaves out the tower, as writers do it.
            let around = [
                [0., 0., 30., 8.],
                [0., 14., 30., 24.],
                [0., 8., 10., 14.],
                [16., 8., 30., 14.],
            ];
            let mut roofs: Vec<_> = around.iter().map(|&r| sheet(key, r, 8., 1)).collect();
            roofs.push(sheet(key, small, 20., 1));
            let got = batch(vec![(key, feet)], roofs);
            let of = |row| {
                got.owned[&(key, row)]
                    .iter()
                    .map(|o| o.0)
                    .collect::<Vec<_>>()
            };
            assert_eq!(of(0), [0, 0, 1, 1, 2, 2, 3, 3], "{ids:?}");
            assert_eq!(of(1), [4, 4], "{ids:?}");
            assert_eq!((got.area.total, got.area.double), (720., 36.));
        }
        // The same outline twice goes to the lowest id.
        let feet = vec![("b", boxed(small)), ("a", boxed(small))];
        let got = batch(vec![(key, feet)], vec![sheet(key, small, 20., 1)]);
        assert_eq!(got.owned.keys().collect::<Vec<_>>(), [&(key, 1)]);
    }

    #[test]
    fn roofs_that_are_too_much_work_have_no_owner() {
        // Many outlines of many edges, one over the other, in one cell.
        let at = [10., 8., 16., 14.];
        let heavy = || {
            let ring = || {
                let mut foot = boxed(at);
                foot.edges.resize(MAX_EDGES, foot.edges[0]);
                foot
            };
            (0..40).map(|_| ("a", ring())).collect::<Vec<_>>()
        };
        let (far, near) = ((9, 0), (0, 0));
        let there = [1162., 8., 1168., 14.];
        let n = OWNER_WORK / (2 * 40 * MAX_EDGES);
        for (n, owned) in [(n - 40, true), (n + 1, false)] {
            let roofs = vec![sheet(near, at, 5., n), sheet(far, there, 5., 1)];
            let cells = vec![(near, heavy()), (far, vec![("b", boxed(there))])];
            let got = batch(cells, roofs);
            assert_eq!(got.owned.contains_key(&(near, 0)), owned);
            // Only that cell. So the answer is the same whatever else is asked.
            assert_eq!(got.owned[&(far, 0)], [(1, 0), (1, 1)]);
            assert_eq!(got.area.unowned > 0., !owned);
        }
    }

    #[test]
    fn outlines_that_are_too_much_work_are_open() {
        let fan = |edges: usize| {
            let mut s = shell(0.);
            let src = s.segs[0].src[..9].to_vec();
            s.segs[0].src = src.repeat(edges - 3);
            s
        };
        assert!(outline(&fan(MAX_EDGES)).is_some());
        assert!(outline(&fan(MAX_EDGES + 1)).is_none());
        let mut left = 100;
        let mut closed = |s: &Shell| foot(s, &None, &mut left).is_some();
        assert!(closed(&fan(9)) && !closed(&fan(5)) && closed(&fan(4)));
    }

    #[test]
    fn the_shape_of_a_roof() {
        let quad = |p: [Point; 4]| [[p[0], p[1], p[2]], [p[0], p[2], p[3]]].map(slope);
        let level = |[x0, y0, x1, y1]: [f64; 4], z| {
            quad([[x0, y0, z], [x1, y0, z], [x1, y1, z], [x0, y1, z]])
        };
        // Two decks, and a stair head with its sides. Heights do not matter.
        let decks = [
            level([0., 0., 10., 6.], 9.),
            level([0., 6., 10., 12.], 3.5),
            quad([[0., 6., 3.5], [10., 6., 3.5], [10., 6., 9.], [0., 6., 9.]]),
        ];
        assert_eq!(slopes(&decks.concat()), (true, None, false));
        // From south to north `a` and `b` up to a ridge of 10 m, by degrees.
        let roof = |a: f64, b: f64, angle: f64, wound: bool| {
            let (s, c) = angle.to_radians().sin_cos();
            let at = |[x, y, z]: Point| [x * c + y * s, y * c - x * s, z];
            let rise = 4.;
            let mut faces = Vec::new();
            for [y0, z0, y1, z1] in [[0., 0., a, rise], [a, rise, a + b, 0.]] {
                let mut p = [[0., y0, z0], [10., y0, z0], [10., y1, z1], [0., y1, z1]].map(at);
                if !wound {
                    p.reverse();
                }
                if y1 > y0 {
                    faces.extend(quad(p));
                }
            }
            slopes(&faces)
        };
        for angle in [0., 2.9, 90., 180., 181., 269.] {
            for wound in [true, false] {
                // `a` faces south before the turn, which goes clockwise.
                let south = (180. + angle) % 360.;
                let turned = |down: Option<f64>, want: f64| {
                    let d = (down.unwrap() - want).rem_euclid(360.);
                    d.min(360. - d) < 1e-6
                };
                let (flat, down, one_way) = roof(6., 4., angle, wound);
                assert!(!flat && !one_way && turned(down, south), "{angle} {down:?}");
                let (flat, down, one_way) = roof(4., 6., angle, wound);
                assert!(!flat && !one_way && turned(down, south + 180.));
                let (flat, down, one_way) = roof(6., 0., angle, wound);
                assert!(!flat && one_way && turned(down, south), "{angle} {down:?}");
            }
        }
        for (a, b) in [(5., 5.00001), (5.00001, 5.)] {
            assert!((roof(a, b, 2.9, true).1.unwrap() - 2.9).abs() < 1e-6);
        }
        // Slopes on both sides of north are one way.
        let split = [(5., [-0.01, 0.5, 0.8]), (5., [0.01, 0.5, 0.8])].map(|(a, n)| (a, unit(n)));
        let (flat, down, one_way) = slopes(&split);
        let down = down.unwrap();
        assert!(!flat && one_way && down.min(360. - down) < 1e-6);
        // A dormer does not tilt a flat roof, and a gentle fall is flat.
        let mut deck = level([0., 0., 10., 10.], 5.).to_vec();
        deck.push((9., unit([0., 1., 1.])));
        assert!(slopes(&deck).0);
        deck.push((9., unit([0., 1., 1.])));
        assert!(!slopes(&deck).0);
        assert!(slopes(&[(1., unit([0.15, 0., 1.]))]).0);
        assert!(!slopes(&[(1., unit([0.2, 0., 1.]))]).0);
    }

    // The sites of tests/synthetic.rs, which says when they are missing.
    fn sites() -> Vec<Site> {
        let list = env::var_os("O3E_SYNTHETIC").unwrap_or_default();
        let folders = env::split_paths(&list).filter(|p| p != Path::new(""));
        folders
            .map(|p| Site::open(&p.join("site"), None, None).unwrap())
            .collect()
    }
    fn with(v: &Value, key: &str, new: Value) -> Value {
        let mut new = Some(new);
        let fields = v.dict().unwrap().iter().map(|(k, v)| {
            let v = if &**k == key {
                new.take().unwrap()
            } else {
                copy(v)
            };
            (k.clone(), v)
        });
        Value::Dict(fields.collect())
    }
    /// Change one building of a cell as if the file had it so.
    fn change(batch: &mut Batch, key: Key, row: usize, new: impl Fn(&Value, &mut Shell) -> Value) {
        let f = batch.facades.get_mut(&key).unwrap();
        let layouts = f.records.field("layouts").unwrap().list().unwrap();
        let mut layouts: Vec<_> = layouts.iter().map(copy).collect();
        layouts[row] = new(&layouts[row], &mut f.shells[row]);
        f.records = with(&f.records, "layouts", Value::List(layouts));
    }

    #[test]
    fn one_bad_record_costs_one_building() {
        for site in sites() {
            let all: Vec<_> = site.cells.keys().copied().collect();
            let mut batch = Batch::load(&site, &all).unwrap();
            let before = batch.list().unwrap();
            let key = before[0].cell;
            change(&mut batch, key, 0, |layout, _| {
                let floors = layout.field("floors").unwrap();
                with(layout, "floors", with(floors, "upper", Value::Null))
            });
            let after = batch.list().unwrap();
            assert_eq!(after[1..], before[1..]);
            assert_eq!(after[0].refuse, Some("rules"));
            assert_eq!(after[0].id, before[0].id);
        }
    }

    #[test]
    fn walls_that_are_too_much_work_are_refused() {
        for site in sites() {
            let all: Vec<_> = site.cells.keys().copied().collect();
            let before = Batch::load(&site, &all).unwrap().list().unwrap();
            let key = before.iter().find(|b| b.n_full > 5000).unwrap().cell;
            let many = |batch: &mut Batch, windows: usize, faces: usize| {
                change(batch, key, 0, |layout, shell| {
                    // The faces again as slivers, which leaves the wall as it is.
                    let src = &mut shell.segs[0].src;
                    let last = src[src.len() - 9..].to_vec();
                    src.extend(last.repeat(faces));
                    let mut walls: Vec<_> = Vec::new();
                    for (i, w) in layout
                        .field("walls")
                        .unwrap()
                        .list()
                        .unwrap()
                        .iter()
                        .enumerate()
                    {
                        let mut e: Vec<_> = Vec::new();
                        for old in w.field("elements").unwrap().list().unwrap() {
                            e.push(copy(old));
                        }
                        if i == 0 {
                            let sign = || vec![Value::Num(1e4), Value::Num(1e4 + 1.)];
                            e.extend((0..windows).map(|_| {
                                dict(vec![
                                    ("type", Value::Str("window".into())),
                                    ("u", Value::List(sign())),
                                    ("v", Value::List(sign())),
                                ])
                            }));
                        }
                        walls.push(with(w, "elements", Value::List(e)));
                    }
                    with(layout, "walls", Value::List(walls))
                });
            };
            // Asked alone and with all others.
            for cells in [&[key][..], &all] {
                for (windows, faces, reason) in [
                    (10, 10, None),
                    (2000, 4000, Some("caps")),
                    (0, 40_000, Some("caps")),
                ] {
                    let mut batch = Batch::load(&site, cells).unwrap();
                    many(&mut batch, windows, faces);
                    let list = batch.list().unwrap();
                    let i = list.iter().position(|b| b.cell == key).unwrap();
                    assert_eq!(list[i].refuse, reason);
                    let others = before.iter().filter(|b| cells.contains(&b.cell));
                    assert!(list[i + 1..].iter().eq(others.skip(i + 1)));
                }
            }
        }
    }

    #[test]
    fn one_call_keeps_only_so_much() {
        for site in sites() {
            let all: Vec<_> = site.cells.keys().copied().collect();
            let batch = Batch::load(&site, &all).unwrap();
            let walls = batch.facades.values().flat_map(|f| &f.shells);
            let walls: usize = walls.flat_map(|s| &s.segs).map(|s| 8 * s.src.len()).sum();
            assert!(walls > 10_000);
            // Cells that only lend their outlines keep nothing else.
            let one = Batch::load(&site, &all[..1]).unwrap();
            for (key, f) in &one.facades {
                assert_eq!(f.shells.is_empty(), *key != all[0], "{key:?}");
            }
            assert!(Batch::load_within(&site, &all, MAX_KEPT / 100).is_ok());
            let e = Batch::load_within(&site, &all, walls).err().unwrap();
            assert!(e == Unsupported("memory") && !e.transient());
        }
    }
}
