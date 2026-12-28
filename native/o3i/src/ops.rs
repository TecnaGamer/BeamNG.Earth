//! The operations of the interface: a JSON request in, one answer (reply.rs) out. Nothing is kept between calls but
//! the opened site, and nothing is written.
use crate::{
    budget,
    material::{self, Look, Paint, Rgb, Tints, DETAIL, GLASS_LIT, MATERIALS},
    reply::{dict, list, num, text, Reply},
    ground::Ground,
    Fail, Opened,
};
use o3e_reader::{digest::sha256, tables::parse_manifest, value::Value};
use o3e_reader_host::{
    buildings::{self, Batch, Building, Part, FLAT_COS},
    hex,
    store::{Cell, Site, CELL_M},
};
use std::{
    collections::{BTreeMap, BTreeSet},
    path::Path,
};

/// Raise with every change of what this crate answers for the same files and request.
const RULES: u32 = 2;
/// Metres the walls reach down from the outline into the ground (buildings.py SKIRT_M).
const SKIRT_M: f64 = 3.;
/// Pictures of the lit glass's map, each its own brightness and hour (francehouse_mesh.py LIT_GLASS_CELLS).
const LIT_CELLS: u64 = 8;

// Nothing is made ready for more than this. A tile asks for some ten cells and some hundred buildings.
const MAX_REQUEST: usize = 4 << 20;
const MAX_CELLS: usize = 256;
const MAX_ITEMS: usize = 4096;
const MAX_VERTICES: usize = 1 << 23;
const MAX_M: f64 = 1e6;

type Key = (i32, i32);
pub type Answer = Result<Reply, Fail>;

fn parse(req: &[u8]) -> Result<Value, Fail> {
    if req.len() > MAX_REQUEST {
        return Err(Fail::Bad("request too long"));
    }
    let doc = parse_manifest(req).map_err(|_| Fail::Bad("request is not JSON"))?;
    doc.dict().map_err(|_| Fail::Bad("request is not an object"))?;
    Ok(doc)
}
pub fn field<'a>(doc: &'a Value, key: &'static str) -> Result<&'a Value, Fail> {
    doc.field(key).map_err(|_| Fail::Bad(key))
}
fn numbers<const N: usize>(v: &Value, key: &'static str) -> Result<[f64; N], Fail> {
    let row = v.list().ok().filter(|row| row.len() == N).ok_or(Fail::Bad(key))?;
    let mut out = [0.; N];
    for (slot, v) in out.iter_mut().zip(row) {
        *slot = v.num().ok().filter(|x| x.abs() <= MAX_M).ok_or(Fail::Bad(key))?;
    }
    Ok(out)
}
fn integer(x: f64) -> Result<i32, Fail> {
    // (at most MAX_M: the conversion is exact)
    if x.fract() == 0. {
        Ok(x as i32)
    } else {
        Err(Fail::Bad("items"))
    }
}

pub fn open(req: &[u8]) -> Result<Opened, Fail> {
    let doc = parse(req)?;
    let optional = |key: &'static str| match doc.get(key) {
        Ok(None | Some(Value::Null)) => Ok(None),
        Ok(Some(Value::Str(s))) => Ok(Some(&**s)),
        _ => Err(Fail::Bad(key)),
    };
    let dir = optional("dir")?.ok_or(Fail::Bad("dir"))?;
    let (dir, area, pin) = (Path::new(dir), optional("area")?, optional("pin")?);
    Ok(match doc.get("ground") {
        Ok(None) => Opened::Site(Box::new(Site::open(dir, area, pin)?)),
        Ok(Some(Value::Bool(true))) => Opened::Ground(Box::new(Ground::open(dir, area.ok_or(Fail::Bad("area"))?, pin)?)),
        _ => return Err(Fail::Bad("ground")),
    })
}

pub fn call(on: &Opened, op: u32, req: &[u8]) -> Result<Vec<u8>, Fail> {
    let doc = parse(req)?;
    let answer = match (on, op) {
        (Opened::Site(site), 1) => info(site),
        (Opened::Site(site), 2) => near(site, &doc),
        (Opened::Site(site), 3) => list_buildings(site, &doc),
        (Opened::Site(site), 4) => mesh(site, &doc),
        (Opened::Ground(ground), 1) => ground.info(),
        (Opened::Ground(ground), 5) => ground.heights(&doc),
        _ => Err(Fail::Bad("no such operation")),
    };
    Ok(answer?.bytes())
}

fn atlas(site: &Site) -> Result<Vec<(String, [f64; 4])>, Fail> {
    // (the bytes were checked when the site was opened)
    let doc = parse_manifest(&site.tables).map_err(o3e_reader_host::Error::from)?;
    let mut out = Vec::new();
    for (name, place) in field(&doc, "cells")?.dict().map_err(o3e_reader_host::Error::from)? {
        out.push((name.to_string(), numbers(place, "cells")?));
    }
    Ok(out)
}

fn info(site: &Site) -> Answer {
    let mut out = Reply::default();
    for (key, value) in [
        ("area", &site.area),
        ("pin", &site.pin),
        ("frame", &site.frame_digest),
        ("tables", &site.tables_sha256),
        ("materials_sha256", &site.materials_sha256),
    ] {
        out.json(key, text(value));
    }
    out.json("rules", (RULES * 1000 + buildings::RULES).to_string());
    out.json("lat0", num(site.frame.lat0));
    out.json("lon0", num(site.frame.lon0));
    out.json("box", list(site.level_box.map(num)));
    let materials = site.materials.iter().map(|m| {
        let map = m.map.as_deref().map_or("null".to_owned(), text);
        list([text(&m.name), map, list(m.color.map(num))])
    });
    out.json("materials", list(materials));
    out.json("cells", dict(atlas(site)?.into_iter().map(|(name, place)| (name, list(place.map(num))))));
    Ok(out)
}

/// The cells that touch the box of a request.
fn touching(site: &Site, doc: &Value) -> Result<Vec<Key>, Fail> {
    let [e0, n0, e1, n1] = numbers(field(doc, "box")?, "box")?;
    let touches = |i: i32, lo: f64, hi: f64| {
        let low = f64::from(i) * CELL_M;
        low <= hi && low + CELL_M >= lo
    };
    let cells = site.cells.keys().copied();
    let cells: Vec<Key> = cells.filter(|&(x, y)| touches(x, e0, e1) && touches(y, n0, n1)).collect();
    if cells.len() > MAX_CELLS {
        return Err(Fail::Bad("box too large"));
    }
    Ok(cells)
}

/// The cells `list_buildings` and `mesh` may read for the buildings of the cells that touch the box: those, the next
/// ones (their roofs) and the ones after (whose outlines may own such a roof: Batch::load). So an answer changes only
/// when a name given here does. From the index alone.
fn near(site: &Site, doc: &Value) -> Answer {
    let touching = touching(site, doc)?;
    let close = |&(x, y): &Key| touching.iter().any(|&(i, j)| x.abs_diff(i) <= 2 && y.abs_diff(j) <= 2);
    let cells = site.cells.iter().filter(|(key, _)| close(key));
    let rows = cells.map(|((x, y), c)| list([x.to_string(), y.to_string(), text(&name(c))]));
    let mut out = Reply::default();
    out.json("cells", list(rows));
    Ok(out)
}

/// What a cell's buildings are made from: its object's root and, where it has one, the digest of the frame its walls
/// are placed with, which is in the index and not in the object.
fn name(cell: &Cell) -> String {
    let frame = cell.frame.map(|f| hex(&sha256(&f.map(f64::to_le_bytes).concat())));
    [hex(&cell.root)].into_iter().chain(frame).collect::<Vec<_>>().join("+")
}

/// Vertices of a building in full and in plain form as `mesh` draws it, 0 of one that is refused.
fn sizes(batch: &Batch, b: &Building) -> Result<(u32, u32), Fail> {
    if b.refuse.is_some() {
        return Ok((0, 0));
    }
    let mut more = 4 * b.foot.len(); // (Mesh::skirt)
    for part in batch.plain(b)?.iter().filter(|p| material::merged(&p.name)) {
        more += faces(part).0.len() - part.p.len(); // (the same roof in both forms)
    }
    Ok((b.n_full + more as u32, b.n_plain + more as u32))
}

type Corner = (usize, [f64; 3]);

/// The corners of a merged roof mesh, each a vertex and the normal of its face, and the triangles of them. Those
/// meshes share corners between slopes, with a normal in between for the light: no good to lay a texture along.
fn faces(part: &Part) -> (Vec<Corner>, Vec<[u32; 3]>) {
    let (mut corners, mut seen) = (Vec::new(), BTreeMap::new());
    let mut triangle = |t: &[u32; 3]| {
        let [a, b, c] = t.map(|v| part.p[v as usize]);
        let ([x, y, z], [u, v, w]) = ([0, 1, 2].map(|k| b[k] - a[k]), [0, 1, 2].map(|k| c[k] - a[k]));
        let n = [y * w - z * v, z * u - x * w, x * v - y * u];
        let len = (n[0] * n[0] + n[1] * n[1] + n[2] * n[2]).sqrt().max(1e-12);
        let n = n.map(|k| k / len);
        let slope = n.map(|k| (k * 100.).round() as i32);
        t.map(|v| {
            *seen.entry((v, slope)).or_insert_with(|| {
                corners.push((v as usize, n));
                corners.len() as u32 - 1
            })
        })
    };
    let triangles = part.t.iter().map(&mut triangle).collect();
    (corners, triangles)
}

/// Every building of the cells that touch the box, those with a `reason` not to be drawn.
fn list_buildings(site: &Site, doc: &Value) -> Answer {
    let batch = Batch::load(site, &touching(site, doc)?)?;
    let all = batch.list()?;
    let n = all.iter().map(|b| sizes(&batch, b)).collect::<Result<Vec<_>, _>>()?;
    let mut out = Reply::default();
    let mut names = |key, get: fn(&Building) -> &str| out.json(key, list(all.iter().map(|b| text(get(b)))));
    names("source", |b| &b.id[1]);
    names("key", |b| &b.id[2]);
    names("wall_name", |b| &b.wall);
    names("roof_name", |b| &b.roof);
    names("reason", |b| b.refuse.unwrap_or(""));
    names("wall_kind", |b| material::wall_kind(&b.wall));
    out.array("cell", all.iter().map(|b| [b.cell.0, b.cell.1]));
    out.column("row", all.iter().map(|b| b.row));
    out.array("foot", all.iter().flat_map(|b| b.foot.iter().copied()));
    let mut end = 0;
    let ends = all.iter().map(|b| {
        end += b.foot.len() as u32;
        end
    });
    out.column("foot_off", [0].into_iter().chain(ends));
    let mut column = |key, get: fn(&Building) -> f64| out.column(key, all.iter().map(get));
    column("z0", |b| b.z0);
    column("base_z", |b| b.base_z);
    column("eave_z", |b| b.eave_z);
    column("top_z", |b| b.top_z);
    column("area", |b| b.area);
    column("closure", |b| b.closure);
    column("cover", |b| b.cover);
    column("down", |b| b.down.unwrap_or(f64::NAN));
    out.column("floors", all.iter().map(|b| b.floors));
    out.column("flat", all.iter().map(|b| u8::from(b.flat)));
    out.column("one_way", all.iter().map(|b| u8::from(b.one_way)));
    out.column("n_full", n.iter().map(|n| n.0));
    out.column("n_plain", n.iter().map(|n| n.1));
    Ok(out)
}

fn tints(doc: &Value, key: &'static str) -> Result<Tints, Fail> {
    let rows = field(doc, key)?.dict().map_err(|_| Fail::Bad(key))?;
    let row = |(name, v): &(std::rc::Rc<str>, Value)| {
        let rgb: Rgb = numbers(v, key)?;
        Ok((name.to_string(), rgb.map(|x| x.clamp(0., 1.))))
    };
    rows.iter().map(row).collect()
}

#[derive(Default)]
struct Mesh {
    p: Vec<[f64; 3]>,
    uv: Vec<[f32; 2]>,
    colour: Vec<[u8; 4]>,
    t: Vec<[u32; 3]>,
    material: Vec<u16>,
    unknown: BTreeSet<String>,
    painted: BTreeSet<String>, // (the names of all materials used)
}

/// FNV-1a: which picture of the lit glass's map a pane shows.
fn hash(id: &str, at: [i64; 3]) -> u64 {
    let place = at.iter().flat_map(|v| v.to_le_bytes());
    let step = |h: u64, b: u8| (h ^ u64::from(b)).wrapping_mul(0x100_0000_01b3);
    id.bytes().chain(place).fold(0xcbf2_9ce4_8422_2325, step)
}

impl Mesh {
    fn vertex(&mut self, p: [f64; 3], uv: [f32; 2], colour: [u8; 4]) {
        self.p.push(p);
        self.uv.push(uv);
        self.colour.push(colour);
    }

    fn part(&mut self, paint: &Paint, b: &Building, part: &Part) {
        self.painted.insert(part.name.clone());
        let first = self.p.len() as u32;
        let mut triangles = |t: &[[u32; 3]]| self.t.extend(t.iter().map(|t| t.map(|v| v + first)));
        if part.name == DETAIL {
            triangles(&part.t);
            return self.details(paint, b, part);
        }
        let (corners, t) = if material::merged(&part.name) {
            faces(part)
        } else {
            (part.n.iter().copied().enumerate().collect(), part.t.clone())
        };
        triangles(&t);
        // (one roof can have flat and steep faces)
        let [steep, flat] = [false, true].map(|flat| paint.plain(&part.name, flat));
        if !flat.1 {
            self.unknown.insert(part.name.clone());
        }
        // (FLAT_COS is between two of the steps in faces(): all faces of one corner are on one side)
        let look = |n: [f64; 3]| if n[2].abs() >= FLAT_COS { flat.0 } else { steep.0 };
        self.material.extend(t.iter().map(|t| look(corners[t[0] as usize].1).material));
        for (v, n) in corners {
            let (p, look) = (part.p[v], look(n));
            self.vertex(p, material::uv(within(b, p), n, look.repeat_m), look.colour);
        }
    }

    /// The detail sheet's faces, each with its own look. The reader writes a face as a fan with corners of its own.
    fn details(&mut self, paint: &Paint, b: &Building, part: &Part) {
        let mut looks = vec![None; part.p.len()];
        for fan in part.t.chunk_by(|s, t| s[0] == t[0]) {
            let corners = || fan.iter().flatten().map(|&v| v as usize);
            let n = corners().count() as f64;
            let middle = [0, 1].map(|k| corners().map(|v| part.uv[v][k]).sum::<f64>() / n);
            let look = paint.detail(middle);
            let uv = if look.material == GLASS_LIT {
                let at = [0, 1, 2].map(|k| (corners().map(|v| part.p[v][k]).sum::<f64>() / n).round() as i64);
                let cell = hash(&b.id[2], at) % LIT_CELLS;
                (cell as f32 + 0.5) / LIT_CELLS as f32
            } else {
                0.5
            };
            self.material.extend(fan.iter().map(|_| look.material));
            for v in corners() {
                looks[v] = Some((look.colour, uv));
            }
        }
        for (p, look) in part.p.iter().zip(looks) {
            let (colour, u) = look.unwrap_or(([255; 4], 0.5));
            self.vertex(*p, [u, 0.5], colour);
        }
    }

    /// The walls go on into the ground, which may lie lower than the files have it.
    fn skirt(&mut self, b: &Building, look: Look) {
        self.painted.insert(b.wall.clone());
        for &[ax, ay, bx, by] in &b.foot {
            let (dx, dy) = (bx - ax, by - ay);
            let len = (dx * dx + dy * dy).sqrt().max(1e-9);
            let n = [dy / len, -dx / len, 0.];
            let (low, first) = (b.base_z - SKIRT_M, self.p.len() as u32);
            for p in [[ax, ay, low], [bx, by, low], [bx, by, b.base_z], [ax, ay, b.base_z]] {
                self.vertex(p, material::uv(within(b, p), n, look.repeat_m), look.colour);
            }
            self.t.extend([[first, first + 1, first + 2], [first, first + 2, first + 3]]);
            self.material.extend([look.material; 2]);
        }
    }
}

/// A point from the building's own corner (small numbers for the texture places).
fn within(b: &Building, [x, y, z]: [f64; 3]) -> [f64; 3] {
    let [e, n, ..] = b.foot[0];
    [x - e, y - n, z - b.base_z]
}

fn mesh(site: &Site, doc: &Value) -> Answer {
    let items = field(doc, "items")?.list().map_err(|_| Fail::Bad("items"))?;
    if items.len() > MAX_ITEMS {
        return Err(Fail::Bad("too many items"));
    }
    let row = |v: &Value| {
        let [x, y, row] = numbers(v, "items")?;
        let row = u32::try_from(integer(row)?).map_err(|_| Fail::Bad("items"))?;
        Ok(((integer(x)?, integer(y)?), row))
    };
    let items: Vec<(Key, u32)> = items.iter().map(row).collect::<Result<_, Fail>>()?;
    let cells: BTreeSet<Key> = items.iter().map(|i| i.0).collect();
    if cells.len() > MAX_CELLS || items.iter().collect::<BTreeSet<_>>().len() != items.len() {
        return Err(Fail::Bad("items"));
    }
    let verts = field(doc, "verts")?.num().ok().filter(|v| *v >= 0.).ok_or(Fail::Bad("verts"))? as u32;
    let paint = Paint {
        own: site.materials.iter().map(|m| (m.name.as_str(), m.color)).collect(),
        tints: tints(doc, "tints")?,
        cells: tints(doc, "cells")?,
        atlas: atlas(site)?,
    };

    let batch = Batch::load(site, &cells.into_iter().collect::<Vec<_>>())?;
    let all = batch.list()?;
    let all: BTreeMap<(Key, u32), &Building> = all.iter().map(|b| ((b.cell, b.row), b)).collect();
    let mut chosen = Vec::new();
    for item in &items {
        chosen.push(*all.get(item).ok_or(Fail::Refused("no such building".to_owned()))?);
    }
    let n = chosen.iter().map(|b| sizes(&batch, b)).collect::<Result<Vec<_>, _>>()?;
    let ids: Vec<_> = chosen.iter().map(|b| format!("{} {} {:?} {}", b.id[1], b.id[2], b.cell, b.row)).collect();
    let form = budget::choose(&n, &ids, verts);

    let mut out = Mesh::default();
    let mut ranges = Vec::new();
    for (b, &form) in chosen.iter().zip(&form) {
        let (v0, t0) = (out.p.len() as u32, out.t.len() as u32);
        if b.refuse.is_none() {
            // (a refused one gets an empty range)
            let parts = if form == 1 { batch.plain(b)? } else { batch.full(b)? };
            for part in &parts {
                out.part(&paint, b, part);
            }
            out.skirt(b, paint.plain(&b.wall, true).0);
        }
        if out.p.len() > MAX_VERTICES {
            return Err(Fail::Refused("too many vertices".to_owned()));
        }
        ranges.push([v0, out.p.len() as u32 - v0, t0, out.t.len() as u32 - t0]);
    }

    let mut reply = Reply::default();
    reply.json("materials", list(MATERIALS.map(text)));
    reply.json("unknown", list(out.unknown.iter().map(|s| text(s))));
    reply.json("painted", list(out.painted.iter().map(|s| text(s))));
    reply.array("P", out.p);
    reply.array("UV", out.uv);
    reply.array("T", out.t);
    reply.column("M", out.material);
    reply.array("C", out.colour);
    reply.array("ranges", ranges);
    reply.column("form", form);
    Ok(reply)
}
