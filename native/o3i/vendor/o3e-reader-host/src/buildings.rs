//! Whole buildings from the cells of a site. Walls name their owner in the
//! file. Roofs do not, so a roof triangle goes to the building whose outline
//! it stands on. That choice reads the same cells whatever a caller asks for.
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
const MAX_EDGES: usize = 4096;
const BASE_TOL_M: f64 = 0.005;
const CLOSURE_M: f64 = 0.01;
const MIN_AREA_M2: f64 = 4.;
const COVER: [f64; 2] = [0.97, 1.10];
const STEP_IN_M: f64 = 0.05;
const FLAT_M: f64 = 0.8;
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
    pub flat: bool,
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
    /// On more than one outline. The lowest id has it.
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
/// the walls around it.
fn foot(shell: &Shell, frame: &Option<[f64; 16]>) -> Option<Foot> {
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
    fn contains(&self, [x, y]: [f64; 2]) -> bool {
        if !(self.lo[0] <= x && x <= self.hi[0] && self.lo[1] <= y && y <= self.hi[1]) {
            return false;
        }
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

fn decode(site: &Site, key: Key, with_roofs: bool) -> Result<(Option<Facades>, Vec<Roof>)> {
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

    let mut facades = None;
    if let (Some(facd), Some(bshl), Some(fmat)) = (facd, bshl, fmat) {
        let records = records::facd(facd)?;
        let layouts = records.field("layouts")?.list()?;
        if layouts.len() > MAX_BUILDINGS {
            return Err(Core(Code::Budget));
        }
        let shells = shell::decode(bshl, layouts)?;
        facades = Some(Facades {
            materials: records::fmat(fmat, layouts.len())?,
            ids: identities(ids, layouts.len()),
            feet: shells.iter().map(|s| foot(s, &cell.frame)).collect(),
            shells,
            records,
            frame: cell.frame,
        });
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
    Ok((facades, roofs))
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
    /// only if bytes are missing. Bytes that cannot be decoded are skipped.
    pub fn load(site: &Site, cells: &[(i32, i32)]) -> Result<Batch> {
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
            match decode(site, key, with_roofs) {
                Ok((facades, roofs)) => {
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
        // The lowest id wins, so that no loading order can change an owner.
        let mut feet = Vec::new();
        for (key, f) in &self.facades {
            for ((row, id), foot) in (0..).zip(&f.ids).zip(&f.feet) {
                if let Some(foot) = foot.as_ref().filter(|f| f.closure <= CLOSURE_M) {
                    feet.push(((id, *key, row), foot));
                }
            }
        }
        for (r, roof) in self.roofs.iter().enumerate() {
            let (x, y) = roof.cell;
            let near = |(i, j): Key| i.abs_diff(x) <= 1 && j.abs_diff(y) <= 1;
            let feet: Vec<_> = feet.iter().filter(|(owner, _)| near(owner.1)).collect();
            for (i, t) in roof.t.iter().enumerate() {
                let t = t.map(|v| roof.p[v as usize]);
                let at = stands_on(t);
                let on = || feet.iter().filter(|(_, foot)| foot.contains(at));
                if self.cells.contains(&roof.cell) {
                    let area = plan_area(t).abs();
                    self.area.total += area;
                    match on().count() {
                        0 => self.area.unowned += area,
                        1 => {}
                        _ => self.area.double += area,
                    }
                }
                if let Some((_, key, row)) = on().map(|(owner, _)| *owner).min() {
                    self.owned.entry((key, row)).or_default().push((r, i));
                }
            }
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
            for row in 0..f.shells.len() {
                let mut b = self.measure(key, f, row)?;
                if b.refuse.is_none() {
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
            cell: key,
            row: row as u32,
            id: f.ids[row].clone(),
            foot: Vec::new(),
            z0,
            base_z: z0,
            eave_z: z0,
            top_z: z0,
            floors: 1 + upper.unwrap_or(0.).clamp(0., 1000.) as u32,
            area: 0.,
            closure: 0.,
            cover: 0.,
            flat: false,
            wall,
            roof: String::new(),
            n_full: 0,
            n_plain: 0,
            refuse: Some("ring"),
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
        let mut add = |name, t: [Point; 3]| {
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
            b.flat = high - low <= FLAT_M;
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
        let f = foot(&shell(0.006), &None).unwrap();
        assert!((f.closure - 0.006).abs() < 1e-9 && (f.area - 80.).abs() < 0.2);
        // Level with the gap, where a ray would pass between the walls.
        for [x, y] in [[1., 0.001], [1., 0.003], [1., 0.005], [5., 4.], [9., 7.997]] {
            assert!(f.contains([x, y]) && !f.contains([-1., y]) && !f.contains([11., y]));
        }
        assert!(foot(&shell(0.011), &None).unwrap().closure > CLOSURE_M);
        // Two opposite walls leave no net gap, one leaves no area either.
        for missing in [&[0][..], &[0, 2], &[0, 1, 2]] {
            let mut s = shell(0.);
            let mut i = 0..;
            s.segs.retain(|_| !missing.contains(&i.next().unwrap()));
            assert!(foot(&s, &None).unwrap().closure > CLOSURE_M);
        }
        for x in [f64::NAN, f64::INFINITY, 1e300] {
            let mut s = shell(0.);
            s.segs[0].src[4] = x;
            assert!(foot(&s, &None).is_none());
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
        let f = foot(&s, &None).unwrap();
        assert_eq!((f.edges.len(), f.closure, f.area), (4, 0., 80.));
        assert!(f.contains([5., 4.]));
    }

    #[test]
    fn flush_sides_belong_to_the_house_behind_them() {
        let f = foot(&shell(0.), &None).unwrap();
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
}
