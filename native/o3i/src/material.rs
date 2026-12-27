//! What a material of the files is drawn with in the game: one of BeamNG.Earth's own building materials (server/
//! buildings.py MATERIALS), its texture tinted so that it shows the mean colour of the files' texture.
use std::collections::BTreeMap;

pub const MATERIALS: [&str; 10] = [
    "bne_bld_stucco",
    "bne_bld_brick",
    "bne_bld_stone",
    "bne_bld_roof_flat",
    "bne_bld_roof_slate",
    "bne_fr_house_glass",
    "bne_fr_house_glass_lit",
    "bne_lm_stone",
    "bne_bld_panel",
    "bne_bld_roof_shingle",
];
/// The mean colour of each one's own texture: buildings.py MAT_MEAN (glass and trim have none).
const MEAN: [[f64; 3]; 10] = [
    [0.795, 0.795, 0.795],
    [0.717, 0.569, 0.513],
    [0.83, 0.818, 0.803],
    [0.432, 0.431, 0.43],
    [0.359, 0.36, 0.388],
    [1., 1., 1.],
    [1., 1., 1.],
    [1., 1., 1.],
    [0.815, 0.815, 0.814],
    [0.585, 0.577, 0.571],
];
const STUCCO: u16 = 0;
const BRICK: u16 = 1;
const STONE: u16 = 2;
const ROOF_FLAT: u16 = 3;
const ROOF_SLATE: u16 = 4;
const GLASS: u16 = 5;
pub const GLASS_LIT: u16 = 6;
const TRIM: u16 = 7;
const PANEL: u16 = 8;
const ROOF_SHINGLE: u16 = 9;

/// Metres per repeat of the wall and the roof textures (buildings.py SIDING_UV_M, ROOF_UV_M).
const WALL_M: f64 = 3.;
const ROOF_M: f64 = 6.;
/// The one sheet of the files with many pictures (windows, doors, trim), each a named cell of it.
pub const DETAIL: &str = "o3e_v_gen_detail";

pub type Rgb = [f64; 3];
/// Texture means of a request, 0..1 as in the image, by the name of the material or cell.
pub type Tints = BTreeMap<String, Rgb>;

/// Material and metres per repeat of a name; None: no rule knows it. `flat`: the face, if of a roof, is flat.
/// A painted or rendered brick wall is smooth, so those words are looked for first.
fn rule(name: &str, flat: bool) -> Option<(u16, f64)> {
    let name = name.strip_prefix("o3e_v_")?;
    if name.starts_with("facade_generic_roof") || name.starts_with("rc_") {
        return Some((if flat { ROOF_FLAT } else { ROOF_SLATE }, ROOF_M));
    }
    if name.starts_with("lib_roof_") || name.starts_with("gen_roof_") {
        return Some((ROOF_SLATE, ROOF_M)); // (the steep part of a main roof)
    }
    let has = |words: &[&str]| words.iter().any(|w| name.contains(w));
    if has(&["painted", "render", "stucco", "concrete"]) {
        Some((STUCCO, WALL_M))
    } else if has(&["brick"]) {
        Some((BRICK, WALL_M))
    } else if has(&["stone", "marble"]) {
        Some((STONE, WALL_M))
    } else {
        // (metal and slate roof extras: plain, in their own colour)
        name.starts_with("roof_").then_some((STUCCO, WALL_M))
    }
}

/// The kind of BNE wall a wall's material is drawn as ("brick"): buildings.py's own (far) mesh has the same one.
pub fn wall_kind(name: &str) -> &'static str {
    let material = rule(name, true).map_or(STUCCO, |r| r.0);
    MATERIALS[usize::from(material)].trim_start_matches("bne_bld_")
}

/// Whether the files keep a material's faces in the roof meshes all buildings of a cell share.
pub fn merged(name: &str) -> bool {
    ["o3e_v_facade_generic_roof", "o3e_v_rc_", "o3e_v_roof_"].iter().any(|s| name.starts_with(s))
}

fn linear(v: f64) -> f64 {
    if v <= 0.04045 {
        v / 12.92
    } else {
        libm::pow((v + 0.055) / 1.055, 2.4)
    }
}
fn srgb(v: f64) -> f64 {
    if v <= 0.0031308 {
        v * 12.92
    } else {
        1.055 * libm::pow(v, 1. / 2.4) - 0.055
    }
}

/// How one triangle is drawn.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Look {
    pub material: u16,
    pub colour: [u8; 4],
    pub repeat_m: f64,
}

/// The looks of one request.
pub struct Paint<'a> {
    /// The files' own colour of each material: linear, multiplied with its texture.
    pub own: BTreeMap<&'a str, Rgb>,
    pub tints: Tints,
    pub cells: Tints,
    /// Where each picture of the detail sheet is: u0, v0, u1, v1.
    pub atlas: Vec<(String, [f64; 4])>,
}

impl Paint<'_> {
    /// A mean of the texture (white: none, or not readable) in the material's own colour, over BNE's texture. No tint
    /// makes a texture lighter: a light roof takes a light texture in place of the dark one (o3i.py LIGHTER), and a
    /// colour still too light is dimmed as a whole, so that its hue stays.
    fn colour(&self, name: &str, mean: Option<&Rgb>, mut material: u16) -> (u16, [u8; 4]) {
        let own = self.own.get(name).copied().unwrap_or([1.; 3]);
        let mean = mean.copied().unwrap_or([1.; 3]);
        let shown = [0, 1, 2].map(|i| srgb(linear(mean[i]) * own[i]).max(0.));
        let over = |material: u16| [0, 1, 2].map(|i| shown[i] / MEAN[usize::from(material)][i]);
        let most = |tint: Rgb| tint.into_iter().fold(1., f64::max);
        if most(over(material)) > 1. {
            material = match material {
                ROOF_FLAT => PANEL,
                ROOF_SLATE => ROOF_SHINGLE,
                other => other,
            };
        }
        let tint = over(material);
        let [r, g, b] = tint.map(|v| (255. * v / most(tint) + 0.5) as u8);
        (material, [r, g, b, 255])
    }

    /// The look of a whole material, and whether a rule knew its name.
    pub fn plain(&self, name: &str, flat: bool) -> (Look, bool) {
        let known = rule(name, flat);
        let (material, repeat_m) = known.unwrap_or((STUCCO, WALL_M));
        let (material, colour) = self.colour(name, self.tints.get(name), material);
        (Look { material, colour, repeat_m }, known.is_some())
    }

    /// The look of a face whose texture place in the detail sheet has the middle `at`. The panes ("bare" pictures)
    /// are glass, the lit ones glow at night; everything else is trim in its mean colour, dark at night.
    pub fn detail(&self, at: [f64; 2]) -> Look {
        let inside = |[a, b, c, d]: [f64; 4]| a <= at[0] && at[0] <= c && b <= at[1] && at[1] <= d;
        let cell = self.atlas.iter().find(|(_, place)| inside(*place)).map(|(name, _)| name.as_str());
        let material = match cell {
            Some("bare_lit") => GLASS_LIT,
            Some(s) if s.starts_with("bare_") => GLASS,
            _ => TRIM,
        };
        let mean = cell.and_then(|c| self.cells.get(c)).or_else(|| self.tints.get(DETAIL));
        let (material, colour) = self.colour(DETAIL, mean, material);
        Look { material, colour, repeat_m: 1. }
    }
}

/// The texture place of a point, relative to the building: over the plan for a level face, else along the face and up
/// it (so a course of bricks or slates is level and as high as on BNE's own walls and roofs). `n`: unit normal.
pub fn uv([x, y, z]: [f64; 3], [nx, ny, nz]: [f64; 3], repeat_m: f64) -> [f32; 2] {
    let h = (nx * nx + ny * ny).sqrt();
    let (u, v) = if h < 0.1 {
        (x, y)
    } else {
        let (ex, ey) = (-ny / h, nx / h); // to the right, seen from outside
        (x * ex + y * ey, z * h - (x * nx + y * ny) / h * nz)
    };
    [(u / repeat_m) as f32, (v / repeat_m) as f32]
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn names() {
        for (name, want) in [
            ("o3e_v_lib_wall_brick_red_brick_old_red_00c", Some("bne_bld_brick")),
            ("o3e_v_lib_wall_brick_painted_white_brick_red_clean_p0c", Some("bne_bld_stucco")),
            ("o3e_v_gen_wall_render_cream", Some("bne_bld_stucco")),
            ("o3e_v_gen_wall_concrete_light", Some("bne_bld_stucco")),
            ("o3e_v_lib_stone_stone_light", Some("bne_bld_stone")),
            ("o3e_v_lib_wall_marble_white", Some("bne_bld_stone")),
            ("o3e_v_lib_roof_slate", Some("bne_bld_roof_slate")),
            ("o3e_v_gen_roof_tile", Some("bne_bld_roof_slate")),
            ("o3e_v_facade_generic_roof_dark", Some("bne_bld_roof_flat")),
            ("o3e_v_rc_806860", Some("bne_bld_roof_flat")),
            ("o3e_v_roof_brick", Some("bne_bld_brick")),
            ("o3e_v_roof_render", Some("bne_bld_stucco")),
            ("o3e_v_roof_metal", Some("bne_bld_stucco")),
            ("o3e_v_gen_wall_glass_curtain", None),
            ("brick", None),
        ] {
            assert_eq!(rule(name, true).map(|r| MATERIALS[usize::from(r.0)]), want, "{name}");
        }
        assert_eq!(rule("o3e_v_rc_806860", false), Some((ROOF_SLATE, ROOF_M)));
    }

    #[test]
    fn colours() {
        let paint = Paint {
            own: [("o3e_v_roof_stone", [0.66, 0.62, 0.0]), (DETAIL, [1.; 3])].into(),
            tints: [("o3e_v_lib_wall_brick_a".to_owned(), [0.3585, 0.569, 0.9])].into(),
            cells: [("bare_lit".to_owned(), [0.8, 0.6, 0.2])].into(),
            atlas: vec![("bare_lit".into(), [0., 0., 0.5, 0.5]), ("solid_slab".into(), [0.5, 0., 1., 0.5])],
        };
        // half the mean red of BNE's brick, all of its green, 1.754 times its blue: dimmed by that, the hue kept
        let (look, known) = paint.plain("o3e_v_lib_wall_brick_a", true);
        assert_eq!((look.colour, known), ([73, 145, 255, 255], true));
        // no texture: the linear colour alone, as the image would show it (0.83, 0.81)
        let (look, _) = paint.plain("o3e_v_roof_stone", true);
        assert_eq!((look.material, look.colour), (STONE, [255, 252, 0, 255]));
        // a roof as dark as BNE's texture keeps it, a lighter one has a light texture
        let roof = |mean: f64, flat| {
            let tints = [("o3e_v_rc_a".to_owned(), [mean, 0.3, 0.3])].into();
            let paint = Paint { own: BTreeMap::new(), tints, cells: Tints::new(), atlas: Vec::new() };
            let look = paint.plain("o3e_v_rc_a", flat).0;
            (look.material, look.colour[0])
        };
        assert_eq!([roof(0.216, true), roof(0.489, true)], [(ROOF_FLAT, 128), (PANEL, 153)]);
        assert_eq!([roof(0.18, false), roof(0.468, false)], [(ROOF_SLATE, 128), (ROOF_SHINGLE, 204)]);
        assert_eq!(paint.detail([0.2, 0.2]).colour, [204, 153, 51, 255]);
        assert_eq!(paint.detail([0.2, 0.2]).material, GLASS_LIT);
        assert_eq!(paint.detail([0.7, 0.2]).material, TRIM);
        assert_eq!(paint.detail([0.2, 0.9]).colour, [255; 4]);
    }

    #[test]
    fn texture_runs_right_and_up() {
        let south = [0., -1., 0.];
        assert_eq!(uv([3., 7., 6.], south, 3.), [1., 2.]);
        assert_eq!(uv([5., 3., 6.], [1., 0., 0.], 3.), [1., 2.]);
        assert_eq!(uv([6., 12., 9.], [0., 0., 1.], 6.), [1., 2.]);
        assert_eq!(uv([6., 12., 9.], [0.; 3], 6.), [1., 2.]);
        // a 3-4-5 slope facing south: 5 m up it are 4 m of plan and 3 m of height
        let n = [0., -0.6, 0.8];
        let [a, b] = [[0., 0., 0.], [2., 4., 3.]].map(|p| uv(p, n, 1.));
        assert!((b[0] - a[0] - 2.).abs() < 1e-6 && (b[1] - a[1] - 5.).abs() < 1e-6, "{a:?} {b:?}");
    }
}
