//! A city pack's tables as the classifier reads them, all from the pack's folder (server/data/citypacks/<id>/, made by
//! the pack's own tools; its NOTICE.md lists them): rules, archetypes, traits, income, atlas, neighbourhoods (YAML
//! written as JSON) and area, zones_open, heritage_osm, axis, supermarkets, open_heights, parks; and pack.json, the
//! pack's own choices the classifier would otherwise have to hard-code (materials, store formats, limits).
//! Required: pack.json, rules.json, archetypes.json, atlas.json, area.json; every other table may be left out (a pack
//! that has no neighbourhoods, parks, axis, heritage polygons, stores, incomes, traits or open heights).
//! The atlas's bands are read by name only here (`bands`): the mesher adds its own view.
use serde::Deserialize;
use serde_json::Value;
use std::collections::{BTreeMap, HashMap, HashSet};
#[cfg(test)]
use std::path::Path;

pub type Mix = BTreeMap<String, f64>;

// ------------------------------------------------------------------------------------------------ rules.json
// (rules.json, archetypes.json, atlas.json and pack.json refuse keys they don't know: a misspelt rule fails at load
// instead of never applying)

#[derive(Debug, Default, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct When {
    pub zone: Option<Vec<String>>,
    pub not_zone: Option<Vec<String>>,
    pub district: Option<Vec<String>>,
    pub cls: Option<Vec<String>>,
    pub min_floors: Option<i64>,
    pub max_floors: Option<i64>,
    pub min_area: Option<f64>,
    pub max_area: Option<f64>,
    pub year: Option<[i64; 2]>,
    pub material: Option<Vec<String>>,
    #[serde(rename = "use")]
    pub use_: Option<Vec<String>>,
    pub name: Option<Vec<String>>,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Row {
    #[serde(default)]
    pub when: Option<When>,
    pub pick: Mix,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Unknown {
    pub max_area: Option<f64>,
    pub pick: Mix,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ZoneRule {
    pub id: String,
    pub known: BTreeMap<String, Mix>,
    #[serde(default)]
    pub avenue: BTreeMap<String, Mix>,
    pub unknown: Vec<Unknown>,
    #[serde(default)]
    pub era: Option<[i64; 2]>,
    #[serde(default)]
    pub district: Option<Vec<String>>,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Heritage {
    pub max_floors: i64,
    #[serde(default)]
    pub zones: Option<Vec<String>>,
    pub pick: Mix,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Park {
    pub max_area: f64,
    pub max_floors: i64,
    pub max_cover: f64,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct UpkeepCfg {
    pub clean_income: f64,
    pub span: f64,
    pub max: f64,
    pub zone_add: BTreeMap<String, f64>,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Rules {
    pub min_area: f64,
    pub avenue_m: f64,
    pub upkeep: UpkeepCfg,
    pub tiers: BTreeMap<String, [i64; 2]>,
    pub skip_classes: Vec<String>,
    pub skip_names: Vec<String>,
    pub park: Park,
    pub global: Vec<Row>,
    pub heritage: Heritage,
    pub default_zone: String,
    pub zones: Vec<ZoneRule>,
    #[serde(default)]
    pub families: BTreeMap<String, Vec<Row>>,
    #[serde(default)]
    pub vocab: Vocab,
}

/// The rules' words for what the map says (`vocab`): a footprint's `use` from its building class, its `material` from
/// its facade material (the first word whose list holds the map's value, lowercased; none: ""). A value belongs to one
/// word at most (checked at load).
#[derive(Debug, Default, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct Vocab {
    #[serde(rename = "use")]
    pub use_: BTreeMap<String, Vec<String>>,
    pub material: BTreeMap<String, Vec<String>>,
}

impl Vocab {
    pub fn word(words: &BTreeMap<String, Vec<String>>, raw: &str) -> String {
        let raw = raw.trim().to_lowercase();
        words.iter().find(|(_, vals)| vals.iter().any(|v| *v == raw)).map_or(String::new(), |(k, _)| k.clone())
    }
}

// ------------------------------------------------------------------------------------------------ archetypes

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Family {
    pub name: String,
    pub weight: f64,
    pub ground: Vec<String>,
    pub upper: Vec<String>,
    #[serde(default)]
    pub top: Option<Vec<String>>,
    #[serde(default)]
    pub side: Option<Vec<String>>,
    // the family's own overrides of the archetype's
    #[serde(default)]
    pub palette: Option<Vec<[f64; 3]>>,
    #[serde(default)]
    pub roof: Option<Vec<(String, f64)>>,
    #[serde(default)]
    pub roof_look: Option<Vec<(String, Vec<[f64; 3]>)>>,
    #[serde(default)]
    pub pitch: Option<f64>,
    #[serde(default)]
    pub continuous: Option<bool>,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Archetype {
    #[serde(default)]
    #[allow(dead_code)] // (a line for people reading the table)
    pub label: Option<String>,
    pub floors: [i64; 2],
    pub floor_h: f64,
    pub ground_h: f64,
    pub families: Vec<Family>,
    pub roof: Vec<(String, f64)>,
    pub pitch: f64,
    pub roof_look: Vec<(String, Vec<[f64; 3]>)>,
    pub wall: String,
    pub palette: Vec<[f64; 3]>,
    pub cornice: f64,
    pub parapet: f64,
    pub balcony: f64,
    pub setback_top: f64,
    pub continuous: bool,
}

#[derive(Debug, Deserialize)]
pub struct Trait {
    pub era: [i64; 2],
    pub materials: BTreeMap<String, f64>,
}

// ------------------------------------------------------------------------------------------------ geometry

pub type Ring = Vec<[f64; 2]>;

/// An outer ring and its holes (lon/lat), with its bounding box.
#[derive(Debug)]
pub struct Poly {
    pub rings: Vec<Ring>,
    pub bbox: [f64; 4], // x0, y0, x1, y1
}

impl Poly {
    pub fn new(rings: Vec<Ring>) -> Poly {
        let (mut x0, mut y0, mut x1, mut y1) = (f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY);
        for p in rings.first().into_iter().flatten() {
            x0 = x0.min(p[0]);
            y0 = y0.min(p[1]);
            x1 = x1.max(p[0]);
            y1 = y1.max(p[1]);
        }
        Poly { rings, bbox: [x0, y0, x1, y1] }
    }

    /// Inside the outer ring and in no hole (a point on the boundary may go either way: real points never sit on one).
    pub fn contains(&self, x: f64, y: f64) -> bool {
        let b = self.bbox;
        x >= b[0] && x <= b[2] && y >= b[1] && y <= b[3] && self.rings.iter().enumerate().all(|(i, r)| inside(r, x, y) == (i == 0))
    }
}

/// Ray casting, the same crossing test as `corridor._inside`.
pub fn inside(ring: &[[f64; 2]], x: f64, y: f64) -> bool {
    let n = ring.len();
    let mut odd = false;
    for i in 0..n {
        let (a, b) = (ring[i], ring[(i + 1) % n]);
        if (a[1] > y) != (b[1] > y) {
            let xi = a[0] + (y - a[1]) * (b[0] - a[0]) / (b[1] - a[1]);
            if x < xi {
                odd = !odd;
            }
        }
    }
    odd
}

/// A GeoJSON position: (x, y), an altitude after them ignored.
#[derive(Deserialize)]
#[serde(untagged)]
enum Position {
    Xy([f64; 2]),
    Xyz([f64; 3]),
}

impl Position {
    fn xy(&self) -> [f64; 2] {
        match *self {
            Position::Xy(p) => p,
            Position::Xyz([x, y, _]) => [x, y],
        }
    }
}

#[derive(Deserialize)]
#[serde(tag = "type", content = "coordinates")]
enum Geometry {
    Polygon(Vec<Vec<Position>>),
    MultiPolygon(Vec<Vec<Vec<Position>>>),
}

#[derive(Deserialize)]
struct Feature {
    properties: Value,
    geometry: Geometry,
}

#[derive(Deserialize)]
struct Collection {
    features: Vec<Feature>,
}

fn polys(g: Geometry) -> Vec<Poly> {
    let rings = |rs: Vec<Vec<Position>>| -> Vec<Ring> { rs.iter().map(|r| r.iter().map(Position::xy).collect()).collect() };
    match g {
        Geometry::Polygon(r) => vec![Poly::new(rings(r))],
        Geometry::MultiPolygon(m) => m.into_iter().map(|r| Poly::new(rings(r))).collect(),
    }
}

// ------------------------------------------------------------------------------------------------ zones

/// A zone polygon's properties: id, type, district (the pack's administrative unit), and for a
/// neighbourhood the rest.
#[derive(Clone, Debug, Default, Deserialize)]
pub struct ZoneProps {
    #[allow(dead_code)] // (read by the tests: the fixtures name the zone polygon)
    pub id: String,
    #[serde(rename = "type")]
    pub type_: String,
    #[serde(default)]
    pub district: String,
    #[serde(default)]
    pub neighbourhood: Option<String>,
    #[serde(default)]
    pub era: Option<[i64; 2]>,
    #[serde(default)]
    pub floors: Option<[i64; 2]>,
    #[serde(default)]
    pub materials: Option<Vec<String>>,
}

#[derive(Debug)]
pub struct Zone {
    pub props: ZoneProps,
    pub polys: Vec<Poly>,
}

#[derive(Debug, Deserialize)]
struct Neighbourhood {
    id: String,
    name: String,
    #[serde(default)]
    district: String,
    #[serde(rename = "type")]
    type_: String,
    era: Option<[i64; 2]>,
    floors: Option<[i64; 2]>,
    materials: Option<Vec<String>>,
    ring: Ring,
}

#[derive(Debug)]
pub struct ParkPoly {
    pub id: String,
    pub cover: f64,
    pub poly: Poly,
}

// ------------------------------------------------------------------------------------------------ corridor etc.

#[derive(Debug)]
pub struct Corridor {
    pub axis: Vec<[f64; 2]>, // lon, lat
    pub buffer_m: f64,
    pub heritage_osm: Vec<(String, Ring)>,
}

#[derive(Clone, Debug, Deserialize)]
pub struct Store {
    pub lat: f64,
    pub lon: f64,
    pub format: String,
    #[serde(default)]
    pub chain: String,
}

pub const CELL: f64 = 1.0 / 5000.0;

pub type Grid<T> = HashMap<(i64, i64), Vec<T>>;

#[derive(Debug)]
pub struct OpenHeights {
    pub grid: Grid<usize>, // record indices, file order within a cell
    pub lat: Vec<f64>,
    pub lon: Vec<f64>,
    pub floors: Vec<i64>,
}

// ------------------------------------------------------------------------------------------------ pack.json

/// The flat roof's look in place of a roof material a flat roof cannot wear (a pitched-roof tile, say).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct FlatRoof {
    pub instead_of: Vec<String>,
    pub look: crate::citypack::model::Look,
}

/// A store format's ground-floor band, on a ground floor at least `min_ground_h` m high.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct FormatBand {
    pub band: String,
    pub min_ground_h: f64,
}

/// What the pack makes of the stores of supermarkets.json: the archetype of a format (a store's footprint gets it
/// outright), the fascia board of an archetype ([z0, z1, w, w_m]), the chains whose stores take `own_family` (their
/// own building) and the rest `chain_family` (with a board), and a format's ground-floor band.
#[derive(Debug, Default, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct Stores {
    pub archetype: BTreeMap<String, String>,
    pub fascia: BTreeMap<String, [f64; 4]>,
    pub own_chains: Vec<String>,
    pub own_family: Option<String>,
    pub chain_family: Option<String>,
    pub format_band: BTreeMap<String, FormatBand>,
}

impl Stores {
    /// An archetype stores get by their format.
    pub fn is_store_archetype(&self, name: &str) -> bool {
        self.archetype.values().any(|a| a == name)
    }
}

/// pack.json: the pack's id and its own choices. `trim`: the material of cornices and string courses; `flat_roof`;
/// `max_floors`: a cap on every building's floors; `top_tier`: the floors tier of a building above every tier of
/// rules.json (else the tier reaching highest). `materials`: every material its buildings may name (the server registers
/// them, citypackbuildings.MATERIALS; checked against the tables at load).
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Pack {
    #[allow(dead_code)] // (the server checks it against the folder's name)
    pub id: String,
    #[allow(dead_code)] // (for people and the server's messages)
    pub name: String,
    pub materials: Vec<String>,
    pub trim: String,
    #[serde(default)]
    pub flat_roof: Option<FlatRoof>,
    #[serde(default)]
    pub max_floors: Option<i64>,
    #[serde(default)]
    pub top_tier: Option<String>,
    #[serde(default)]
    pub stores: Stores,
}

impl Pack {
    /// `look` as a flat roof wears it.
    pub fn flat_roof_look(&self, look: &crate::citypack::model::Look) -> Option<&crate::citypack::model::Look> {
        self.flat_roof.as_ref().filter(|f| f.instead_of.contains(&look.0)).map(|f| &f.look)
    }
}

#[derive(Debug)]
pub struct Tables {
    pub pack: Pack,
    pub rules: Rules,
    pub archetypes: BTreeMap<String, Archetype>,
    pub traits: BTreeMap<String, Trait>,
    pub income: BTreeMap<String, f64>,
    pub bands: HashSet<String>,
    pub area: Vec<Poly>,
    pub zones: Vec<Zone>,
    pub parks: Vec<ParkPoly>,
    pub frame: crate::citypack::classify::corridor::Frame,
    pub stores: Grid<Store>,
    pub heights: Option<OpenHeights>,
    pub atlas: Atlas,
}

/// A text file of the tests (a table, a fixture), gunzipped when its name ends in `.gz`; panics naming it.
#[cfg(test)]
pub fn read(p: &Path) -> String {
    let mut s = String::new();
    let f = std::fs::File::open(p).unwrap_or_else(|e| panic!("{}: {e}", p.display()));
    let r = if p.extension().is_some_and(|e| e == "gz") {
        std::io::Read::read_to_string(&mut flate2::read::GzDecoder::new(f), &mut s)
    } else {
        std::io::Read::read_to_string(&mut std::io::BufReader::new(f), &mut s)
    };
    r.unwrap_or_else(|e| panic!("{}: {e}", p.display()));
    s
}

/// What a pack's tables may be at most, so a damaged or oversized one stops the load instead of exhausting memory (the
/// server bounds the files' own sizes, citypackbuildings.MAX_FILE_BYTES): the bytes a `.gz` file expands to, and the
/// rows of the tables indexed by place (open heights, stores).
pub struct Limits {
    pub expanded: usize,
    pub rows: usize,
}

/// The first pack: 5.1 MB expanded, 458k rows.
pub const LIMITS: Limits = Limits { expanded: 32 << 20, rows: 2_000_000 };

/// The most floors a table may give a footprint.
const MAX_FLOORS: i64 = 1000;

fn is_lon_lat(lon: f64, lat: f64) -> bool {
    lon.abs() <= 180.0 && lat.abs() <= 90.0
}

/// A pack's data files by name, as the server read them once (citypackbuildings._snapshot: the bytes its cache key
/// hashes): the tables are parsed from these, never from the disk.
struct Files<'a>(&'a HashMap<&'a str, &'a [u8]>, &'a Limits);

impl Files<'_> {
    /// A table the pack may leave out: None when it has no such file. A `.gz` one is expanded.
    fn optional<T: for<'a> Deserialize<'a>>(&self, name: &str) -> Result<Option<T>, String> {
        let Some(&data) = self.0.get(name) else { return Ok(None) };
        let mut expanded = vec![];
        let data = if name.ends_with(".gz") {
            let max = self.1.expanded;
            let mut gz = std::io::Read::take(flate2::read::GzDecoder::new(data), max as u64 + 1);
            std::io::Read::read_to_end(&mut gz, &mut expanded).map_err(|e| format!("{name}: {e}"))?;
            if expanded.len() > max {
                return Err(format!("{name}: expands past {max} bytes"));
            }
            &expanded
        } else {
            data
        };
        serde_json::from_slice(data).map(Some).map_err(|e| format!("{name}: {e}"))
    }

    fn json<T: for<'a> Deserialize<'a>>(&self, name: &str) -> Result<T, String> {
        self.optional(name)?.ok_or_else(|| format!("{name}: no such file"))
    }
}

#[derive(Deserialize)]
struct NamedRing {
    name: String,
    ring: Ring,
}

#[derive(Deserialize)]
struct ParkRow {
    id: String,
    cover: f64,
    rings: Vec<Ring>,
}

#[derive(Deserialize)]
struct ParksDoc {
    parks: Vec<ParkRow>,
}

#[derive(Deserialize)]
struct AxisDoc {
    axis: Vec<[f64; 2]>,
    buffer_m: f64,
}

#[derive(Deserialize)]
struct HeritageDoc {
    zones: Vec<NamedRing>,
}

#[derive(Deserialize)]
struct StoresDoc {
    stores: Vec<Store>,
}

#[derive(Deserialize)]
struct HeightsDoc {
    scale: f64,
    lat0: i64,
    lon0: i64,
    columns: HeightColumns,
    #[serde(default)]
    tower: BTreeMap<String, i64>,
}

#[derive(Deserialize)]
struct HeightColumns {
    dlat: Vec<i64>,
    lon: Vec<i64>,
    floors: Vec<i64>,
}

/// Every point of a table is a longitude and a latitude.
fn check_points<'a>(file: &str, points: impl IntoIterator<Item = &'a [f64; 2]>) -> Result<(), String> {
    match points.into_iter().find(|p| !is_lon_lat(p[0], p[1])) {
        Some(p) => Err(format!("{file}: a point that is not a longitude and latitude ({p:?})")),
        None => Ok(()),
    }
}

/// Every ring of a table has at least 3 points (check_points).
fn check_rings<'a>(file: &str, rings: impl IntoIterator<Item = &'a Ring>) -> Result<(), String> {
    for r in rings {
        if r.len() < 3 {
            return Err(format!("{file}: a ring of {} points", r.len()));
        }
        check_points(file, r)?;
    }
    Ok(())
}

impl Tables {
    /// `from_files` of a pack's folder (the tests).
    #[cfg(test)]
    pub fn load(dir: &Path) -> Result<Tables, String> {
        let files: HashMap<String, Vec<u8>> = std::fs::read_dir(dir)
            .map_err(|e| format!("{}: {e}", dir.display()))?
            .map(|e| e.unwrap().path())
            .filter(|p| p.is_file())
            .map(|p| (p.file_name().unwrap().to_string_lossy().into_owned(), std::fs::read(&p).unwrap()))
            .collect();
        Tables::from_files(&files.iter().map(|(name, data)| (name.as_str(), data.as_slice())).collect())
    }

    /// The pack's tables, checked (`check`): an error names the file and what is wrong.
    pub fn from_files(files: &HashMap<&str, &[u8]>) -> Result<Tables, String> {
        Tables::from_files_within(files, &LIMITS)
    }

    pub fn from_files_within(files: &HashMap<&str, &[u8]>, limits: &Limits) -> Result<Tables, String> {
        let f = Files(files, limits);
        let pack: Pack = f.json("pack.json")?;
        let rules: Rules = f.json("rules.json")?;
        let archetypes = f.json("archetypes.json")?;
        let traits = f.optional("traits.json")?.unwrap_or_default();
        let income = f.optional("income.json")?.unwrap_or_default();
        let atlas: Atlas = f.json("atlas.json")?;
        let bands = atlas.bands.keys().cloned().collect();

        let area_doc: Collection = f.json("area.json")?;
        let area: Vec<Poly> = area_doc.features.into_iter().flat_map(|f| polys(f.geometry)).collect();
        if area.is_empty() {
            return Err("area.json: no polygon".into());
        }
        check_rings("area.json", area.iter().flat_map(|p| &p.rings))?;

        // priority order with the open setup: the hand-drawn neighbourhoods, then zones_open.json
        let mut zones: Vec<Zone> = f.optional::<Vec<Neighbourhood>>("neighbourhoods.json")?
            .unwrap_or_default()
            .into_iter()
            .map(|n| Zone {
                props: ZoneProps {
                    id: n.id,
                    type_: n.type_,
                    district: n.district,
                    neighbourhood: Some(n.name),
                    era: n.era,
                    floors: n.floors,
                    materials: n.materials,
                },
                polys: vec![Poly::new(vec![n.ring])],
            })
            .collect();
        for ft in f.optional::<Collection>("zones_open.json")?.map_or(vec![], |c| c.features) {
            let props = serde_json::from_value(ft.properties).map_err(|e| format!("zones_open.json: {e}"))?;
            zones.push(Zone { props, polys: polys(ft.geometry) });
        }
        check_rings("neighbourhoods.json / zones_open.json", zones.iter().flat_map(|z| z.polys.iter().flat_map(|p| &p.rings)))?;

        let parks: Vec<ParkPoly> = f.optional::<ParksDoc>("parks.json")?
            .map_or(vec![], |d| d.parks)
            .into_iter()
            .map(|p| ParkPoly { id: p.id, cover: p.cover, poly: Poly::new(p.rings) })
            .collect();
        check_rings("parks.json", parks.iter().flat_map(|p| &p.poly.rings))?;

        // no axis.json: no corridor (no building is on the avenue); no heritage_osm.json: no heritage polygons
        let axis = f.optional::<AxisDoc>("axis.json")?.unwrap_or(AxisDoc { axis: vec![], buffer_m: 0.0 });
        check_points("axis.json", &axis.axis)?;
        let heritage = f.optional::<HeritageDoc>("heritage_osm.json")?.map_or(vec![], |d| d.zones);
        check_rings("heritage_osm.json", heritage.iter().map(|h| &h.ring))?;
        let corridor = Corridor {
            axis: axis.axis,
            buffer_m: axis.buffer_m,
            heritage_osm: heritage.into_iter().map(|h| (h.name, h.ring)).collect(),
        };

        let mut stores: Grid<Store> = HashMap::new();
        let rows = f.optional::<StoresDoc>("supermarkets.json")?.map_or(vec![], |d| d.stores);
        if rows.len() > limits.rows {
            return Err(format!("supermarkets.json: {} rows, over {}", rows.len(), limits.rows));
        }
        for s in rows {
            if !is_lon_lat(s.lon, s.lat) {
                return Err(format!("supermarkets.json: a store that is not at a longitude and latitude ({}, {})", s.lon, s.lat));
            }
            stores.entry(((s.lat / CELL).floor() as i64, (s.lon / CELL).floor() as i64)).or_default().push(s);
        }

        let heights = match f.optional::<HeightsDoc>("open_heights.json.gz")? {
            None => None,
            Some(d) => {
                let (dlat, dlon, fl) = (d.columns.dlat, d.columns.lon, d.columns.floors);
                if dlat.len() != fl.len() || dlon.len() != fl.len() {
                    return Err("open_heights.json.gz: columns of different lengths".into());
                }
                if fl.len() > limits.rows {
                    return Err(format!("open_heights.json.gz: {} rows, over {}", fl.len(), limits.rows));
                }
                if let Some(v) = fl.iter().chain(d.tower.values()).find(|v| !(0..=MAX_FLOORS).contains(*v)) {
                    return Err(format!("open_heights.json.gz: {v} floors, out of range"));
                }
                if !(d.scale > 0.0) {
                    return Err(format!("open_heights.json.gz: scale {} is not above 0", d.scale));
                }
                let mut tower = vec![0i64; fl.len()];
                for (i, v) in d.tower {
                    let i = i.parse::<usize>().ok().filter(|i| *i < fl.len());
                    let i = i.ok_or("open_heights.json.gz: a tower index out of range")?;
                    tower[i] = v;
                }
                let (mut lat, mut lon, mut acc) = (vec![], vec![], d.lat0);
                let mut grid: Grid<usize> = HashMap::new();
                for n in 0..fl.len() {
                    let (Some(y), Some(x)) = (acc.checked_add(dlat[n]), d.lon0.checked_add(dlon[n])) else {
                        return Err(format!("open_heights.json.gz: row {n} overflows"));
                    };
                    acc = y;
                    let (y, x) = (y as f64 / d.scale, x as f64 / d.scale);
                    if !is_lon_lat(x, y) {
                        return Err(format!("open_heights.json.gz: row {n} is not at a longitude and latitude ({x}, {y})"));
                    }
                    lat.push(y);
                    lon.push(x);
                    grid.entry(((lat[n] / CELL).floor() as i64, (lon[n] / CELL).floor() as i64)).or_default().push(n);
                }
                Some(OpenHeights { grid, lat, lon, floors: (0..fl.len()).map(|n| fl[n].max(tower[n])).collect() })
            }
        };

        // the equirectangular frame's origin: the axis' mean point, else the middle of the area's bounding box
        let b = area.iter().fold([f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY], |b, p| {
            [b[0].min(p.bbox[0]), b[1].min(p.bbox[1]), b[2].max(p.bbox[2]), b[3].max(p.bbox[3])]
        });
        let frame = crate::citypack::classify::corridor::Frame::new(&corridor, ((b[1] + b[3]) / 2.0, (b[0] + b[2]) / 2.0));
        let t = Tables { pack, rules, archetypes, traits, income, bands, area, zones, parks, frame, stores, heights, atlas };
        t.check()?;
        Ok(t)
    }

    /// The cross-references between the tables, so a broken pack fails at load and not on a footprint: every archetype
    /// the rules, pack.json and the families name exists; every zone's `known` has every tier; every archetype has
    /// families, each with ground and upper bands, a palette, roofs and roof looks; every band they name is in atlas.json;
    /// every material a building can wear is in pack.json's `materials` (the server registers those). The atlas may
    /// hold more bands (the pack's other sheets): those are not checked.
    fn check(&self) -> Result<(), String> {
        let (r, p) = (&self.rules, &self.pack);
        let arch = |file: &str, what: &str, name: &str| -> Result<(), String> {
            if self.archetypes.contains_key(name) { Ok(()) } else { Err(format!("{file}: {what} names archetype {name:?}, not in archetypes.json")) }
        };
        let mats: HashSet<&str> = p.materials.iter().map(String::as_str).collect();
        let mat = |file: &str, what: &str, name: &str| -> Result<(), String> {
            if mats.contains(name) { Ok(()) } else { Err(format!("{file}: {what} names material {name:?}, not in pack.json's materials")) }
        };
        // a band a building can wear (and its clean twin, upkeep.rs): in atlas.json, its material in pack.json's, its slot
        // and bays in range; "@name": tile material `name`
        let band = |file: &str, what: &str, name: &str| -> Result<(), String> {
            if let Some(m) = name.strip_prefix('@') {
                return mat(file, what, m);
            }
            let twin = format!("{name}_clean");
            for (n, required) in [(name, true), (twin.as_str(), false)] {
                match self.atlas.bands.get(n) {
                    None if required => return Err(format!("{file}: {what} names band {n:?}, not in atlas.json")),
                    None => {}
                    Some(b) => {
                        mat("atlas.json", &format!("band {n:?}"), &b.material)?;
                        if b.bays < 1 || !(0..SLOTS as i64).contains(&b.slot) || !(b.w_m > 0.0) {
                            return Err(format!("atlas.json: band {n:?}: bays {}, slot {} or width {} out of range", b.bays, b.slot, b.w_m));
                        }
                    }
                }
            }
            Ok(())
        };
        let mix = |what: &str, m: &Mix| -> Result<(), String> {
            if m.is_empty() || m.values().any(|w| !(w.is_finite() && *w >= 0.0)) || m.values().sum::<f64>() <= 0.0 {
                return Err(format!("rules.json: {what}: an empty mix or a weight that is not a positive number"));
            }
            m.keys().try_for_each(|k| arch("rules.json", what, k))
        };

        if r.tiers.is_empty() {
            return Err("rules.json: no tiers".into());
        }
        // the tiers run from 1 floor up without a gap or an overlap, so a building is outside every tier only when it
        // has more floors than the highest one reaches (it then takes pack.json's top_tier)
        let mut spans: Vec<(&String, &[i64; 2])> = r.tiers.iter().collect();
        spans.sort_by_key(|(_, s)| s[0]);
        let mut next = 1;
        for (name, s) in spans {
            if s[0] != next || s[1] < s[0] {
                return Err(format!("rules.json: tier {name:?} {s:?}: the tiers must run from 1 floor up, each starting the floor after the last one ends"));
            }
            next = s[1] + 1;
        }
        for (i, g) in r.global.iter().enumerate() {
            if g.when.is_none() {
                return Err(format!("rules.json: global[{i}] has no `when`"));
            }
            mix(&format!("global[{i}]"), &g.pick)?;
        }
        mix("heritage", &r.heritage.pick)?;
        if !r.zones.iter().any(|z| z.id == r.default_zone && z.district.is_none()) {
            return Err(format!("rules.json: default_zone {:?} has no entry without `district`", r.default_zone));
        }
        for z in &r.zones {
            for t in r.tiers.keys() {
                let m = z.known.get(t).ok_or_else(|| format!("rules.json: zone {:?}: `known` has no tier {t:?}", z.id))?;
                mix(&format!("zone {:?} known {t}", z.id), m)?;
            }
            for (t, m) in &z.avenue {
                if !r.tiers.contains_key(t) {
                    return Err(format!("rules.json: zone {:?}: `avenue` names tier {t:?}, not in tiers", z.id));
                }
                if !m.is_empty() {
                    mix(&format!("zone {:?} avenue {t}", z.id), m)?;
                }
            }
            if z.unknown.last().map_or(true, |u| u.max_area.is_some()) {
                return Err(format!("rules.json: zone {:?}: `unknown` must end with a row without max_area", z.id));
            }
            for u in &z.unknown {
                mix(&format!("zone {:?} unknown", z.id), &u.pick)?;
            }
        }
        for (name, rows) in &r.families {
            arch("rules.json", "families", name)?;
            for row in rows {
                for fam in row.pick.keys() {
                    if !self.archetypes[name].families.iter().any(|f| &f.name == fam) {
                        return Err(format!("rules.json: families of {name:?} pick family {fam:?}, not one of the archetype's"));
                    }
                }
            }
        }
        if let Some(top) = &p.top_tier {
            if !r.tiers.contains_key(top) {
                return Err(format!("pack.json: top_tier {top:?} is not a tier of rules.json"));
            }
        }
        let st = &p.stores;
        for (format, a) in &st.archetype {
            arch("pack.json", &format!("stores.archetype {format:?}"), a)?;
        }
        for a in st.fascia.keys() {
            arch("pack.json", "stores.fascia", a)?;
        }
        for (format, fb) in &st.format_band {
            band("pack.json", &format!("stores.format_band {format:?}"), &fb.band)?;
        }
        mat("pack.json", "trim", &p.trim)?;
        if let Some(fr) = &p.flat_roof {
            mat("pack.json", "flat_roof.look", &fr.look.0)?;
        }
        for (name, a) in &self.archetypes {
            let file = "archetypes.json";
            let what = format!("archetype {name:?}");
            if a.families.is_empty() || a.palette.is_empty() || a.roof.is_empty() || a.roof_look.is_empty() || a.roof_look.iter().any(|l| l.1.is_empty()) {
                return Err(format!("{file}: {what}: no families, palette, roofs or roof looks (or a roof look without tints)"));
            }
            if a.floors[0] < 1 || a.floors[0] > a.floors[1] {
                return Err(format!("{file}: {what}: floors {:?}", a.floors));
            }
            mat(file, &what, &a.wall)?;
            for (m, _) in &a.roof_look {
                mat(file, &what, m)?;
            }
            for fam in &a.families {
                let what = format!("archetype {name:?} family {:?}", fam.name);
                if fam.ground.is_empty() || fam.upper.is_empty() {
                    return Err(format!("{file}: {what}: no ground or upper bands"));
                }
                if fam.palette.as_ref().is_some_and(|v| v.is_empty()) || fam.roof.as_ref().is_some_and(|v| v.is_empty())
                    || fam.roof_look.as_ref().is_some_and(|v| v.is_empty() || v.iter().any(|l| l.1.is_empty()))
                {
                    return Err(format!("{file}: {what}: an empty palette, roof list or roof look"));
                }
                for b in fam.ground.iter().chain(&fam.upper).chain(fam.top.iter().flatten()).chain(fam.side.iter().flatten()) {
                    band(file, &what, b)?;
                }
                for (m, _) in fam.roof_look.iter().flatten() {
                    mat(file, &what, m)?;
                }
            }
        }
        let mut seen = HashSet::new();
        for (kind, words) in [("use", &r.vocab.use_), ("material", &r.vocab.material)] {
            seen.clear();
            for raw in words.values().flatten() {
                if !seen.insert(raw.as_str()) {
                    return Err(format!("rules.json: vocab.{kind}: {raw:?} belongs to two words"));
                }
            }
        }
        Ok(())
    }
}

/// Bands per texture sheet (the sheet layout of atlas.json).
pub const SLOTS: f64 = 8.0;

/// One band of a texture sheet (`atlas.Band`): `slot` is its row, `bays` window columns over `w_m` metres.
#[derive(Debug, Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Band {
    pub material: String,
    pub slot: i64,
    #[allow(dead_code)] // (the band's height in its sheet: the mesher scales by floor height)
    pub h_m: f64,
    pub w_m: f64,
    pub bays: i64,
}

impl Band {
    pub fn v(&self) -> (f64, f64) {
        (1.0 - (self.slot + 1) as f64 / SLOTS, 1.0 - self.slot as f64 / SLOTS)
    }
    pub fn bay_m(&self) -> f64 {
        self.w_m / self.bays as f64
    }
}

/// atlas.json: the bands of the sheets and the metres one repeat of a tile material covers.
#[derive(Debug, Clone, Default, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Atlas {
    pub bands: HashMap<String, Band>,
    pub tiles: HashMap<String, (f64, f64)>,
}

impl Atlas {
    #[cfg(test)]
    pub fn load(dir: &Path) -> Atlas {
        serde_json::from_str(&read(&dir.join("atlas.json"))).unwrap_or_else(|e| panic!("atlas.json: {e}"))
    }
    /// The metres one repeat of a tile material covers: (3, 3) for a material that is not a tile.
    pub fn tile_m(&self, material: &str) -> (f64, f64) {
        self.tiles.get(material).copied().unwrap_or((3.0, 3.0))
    }
    pub fn band(&self, name: &str) -> &Band {
        self.bands.get(name).unwrap_or_else(|| panic!("no band {name} in atlas.json"))
    }
}
