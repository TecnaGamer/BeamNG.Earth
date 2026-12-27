//! Rectilinear rules in facade_expand.mjs call order. A part number describes
//! the writer, so e.g. glass emitted by a frame belongs to the frame.
use super::{
    elements_arch::Arch,
    emit::{Out, Tag},
    geom2d::{Point, Rect},
    segments::{Segment, Vec3},
    walls::Material,
};
use crate::{
    error::{Code::RecordShape, Result},
    fmath,
    value::{count, present, truthy, Value},
};

pub(super) type Cell = [Point; 4];
pub(super) type Quad = [Vec3; 4];
pub(super) const FRONT: Vec3 = [0., 0., 1.];
pub(super) const UP: Vec3 = [0., 1., 0.];
pub(super) const DOWN: Vec3 = [0., -1., 0.];
const LEFT: Vec3 = [-1., 0., 0.];
const RIGHT: Vec3 = [1., 0., 0.];

pub(super) struct Element<'s, 'a> {
    pub(super) out: &'s mut Out<'a>,
    pub(super) seg: &'s Segment,
    pub(super) tag: Tag,
    pub(super) rect: Rect,
    pub(super) depth: f64,
}

pub(super) fn emit(
    out: &mut Out,
    seg: &Segment,
    tag: Tag,
    e: &Value,
    rect: Rect,
    wall: Material,
) -> Result<()> {
    let depth = e.field("depth")?.num()?;
    let mut writer = Element {
        out,
        seg,
        tag,
        rect,
        depth,
    };
    match tag.etype {
        1 | 2 => writer.window(e, wall),
        3 => writer.door(e, wall),
        4 | 5 => writer.shop(e, wall),
        6 => writer.portal(e, wall),
        7 => writer.column(e),
        8 => writer.balconette(e),
        9 => writer.console(writer.cell(e, "material")?),
        10 => writer.balcony(e),
        11 => writer.oriel(e),
        12 => writer.stoop(e),
        13 => writer.shutter(e),
        14 => writer.cornice(e),
        15 => {
            let [a, c, v0, v1] = rect;
            let faces = match e.get("faces")? {
                Some(f) => f.str()?,
                None => "ftblr",
            };
            writer.block(
                39,
                [a, c, v0, v1, 0., depth],
                faces,
                writer.cell(e, "material")?,
            )
        }
        16 => writer.awning(e),
        _ => Err(RecordShape.at(0)),
    }
}

pub(super) fn enabled<'a>(v: &'a Value, key: &str) -> Result<Option<&'a Value>> {
    Ok(v.get(key)?.filter(|x| truthy(Some(x))))
}

pub(super) fn front([a, c, v0, v1]: Rect, w: f64) -> Quad {
    [[a, v0, w], [c, v0, w], [c, v1, w], [a, v1, w]]
}

// Left, right and upper inside faces. The frame starts at the back and
// runs forward, the reveal starts on the wall and runs inward.
pub(super) fn inside([a, c, v0, v1]: Rect, w: f64, z: f64) -> [(Quad, Vec3); 3] {
    [
        ([[a, v0, w], [a, v0, z], [a, v1, z], [a, v1, w]], RIGHT),
        ([[c, v0, z], [c, v0, w], [c, v1, w], [c, v1, z]], LEFT),
        ([[a, v1, w], [a, v1, z], [c, v1, z], [c, v1, w]], DOWN),
    ]
}
pub(super) fn bottom([a, c, v0, _]: Rect, w: f64, z: f64) -> Quad {
    [[a, v0, z], [a, v0, w], [c, v0, w], [c, v0, z]]
}

impl Element<'_, '_> {
    pub(super) fn cell(&self, v: &Value, k: &str) -> Result<Cell> {
        self.out.cell(v.field(k)?.str()?)
    }
    pub(super) fn block(
        &mut self,
        part: u8,
        bounds: [f64; 6],
        faces: &str,
        uv: Cell,
    ) -> Result<()> {
        self.out.box_faces(
            Tag { part, ..self.tag },
            self.out.constant("MAT_DETAIL")?,
            self.seg,
            bounds,
            faces,
            Some(uv),
        )
    }
    pub(super) fn quad(&mut self, part: u8, pts: Quad, n: Vec3, uv: Cell) -> Result<()> {
        self.out.quad(
            Tag { part, ..self.tag },
            self.out.constant("MAT_DETAIL")?,
            self.seg,
            pts.to_vec(),
            n,
            uv.to_vec(),
            false,
        )
    }
    pub(super) fn pane(&mut self, part: u8, r: Rect, w: f64, uv: Cell) -> Result<()> {
        self.quad(part, front(r, w), FRONT, uv)
    }

    fn reveals(&mut self, wall: Material, sill: bool) -> Result<()> {
        let lower = (!sill).then(|| (bottom(self.rect, 0., -self.depth), UP));
        self.reveal_faces(
            wall,
            0,
            inside(self.rect, 0., -self.depth).into_iter().chain(lower),
        )
    }

    pub(super) fn reveal_faces(
        &mut self,
        wall: Material,
        sub: u8,
        faces: impl Iterator<Item = (Quad, Vec3)>,
    ) -> Result<()> {
        let key = format!("{}{}", self.out.constant("WALL_PREFIX")?, wall.key);
        let [ru, rv] = wall.repeat;
        for (pts, n) in faces {
            let uv = pts.map(|[u, v, w]| [(u - w) / ru, v / rv]);
            self.out.quad(
                Tag {
                    part: 10,
                    sub,
                    ..self.tag
                },
                &key,
                self.seg,
                pts.to_vec(),
                n,
                uv.to_vec(),
                false,
            )?;
        }
        Ok(())
    }

    fn window(&mut self, e: &Value, wall: Material) -> Result<()> {
        let ar = enabled(e, "arch")?;
        let arch = ar.map(|v| Arch::read(self.rect, v)).transpose()?;
        // Sill and lintel are independent, even when the opening is arched.
        if let Some(g) = &arch {
            self.arch_reveals(g, wall, present(e.get("sill")?))?;
            let fr = e.field("frame")?;
            let glass = self.cell(e, "glass")?;
            if fr.field("style")?.str()? == "modelled" {
                self.frame_arched(g, fr, glass)?;
            } else {
                self.arch_pane(g, 11, glass)?;
            }
        } else {
            self.reveals(wall, present(e.get("sill")?))?;
            let fr = e.field("frame")?;
            let glass = self.cell(e, "glass")?;
            if fr.field("style")?.str()? == "modelled" {
                self.frame(fr, glass)?;
            } else {
                self.pane(11, self.rect, -self.depth, glass)?;
            }
        }
        if let Some(s) = enabled(e, "sill")? {
            self.trim(13, s)?;
        }
        if let Some(li) = enabled(e, "lintel")? {
            self.trim(14, li)?;
        }
        let mut base = self.rect[3];
        if let (Some(g), Some(ar)) = (&arch, ar) {
            if let Some(trim) = enabled(ar, "trim")? {
                self.archivolt(g, trim)?;
                base = base + trim.field("h")?.num()? + 0.02;
            }
            if let Some(key) = enabled(ar, "key")? {
                self.keystone(g, key)?;
                base = fmath::js_max(base, self.rect[3] - 0.06 + key.field("h")?.num()? + 0.01);
            }
        }
        if let Some(sr) = enabled(e, "surround")? {
            self.surround(sr, base)?;
        }
        if let Some(hd) = enabled(e, "hood")? {
            self.hood(hd)?;
        }
        Ok(())
    }

    fn door(&mut self, e: &Value, wall: Material) -> Result<()> {
        let [a, c, v0, v1] = self.rect;
        let w = -self.depth;
        if let Some(ar) = enabled(e, "arch")? {
            let g = Arch::read(self.rect, ar)?;
            self.arch_reveals(&g, wall, false)?;
            self.arch_pane(&g, 11, self.cell(e, "material")?)?;
            if let Some(trim) = enabled(ar, "trim")? {
                self.archivolt(&g, trim)?;
            }
        } else {
            self.reveals(wall, false)?;
            let leaf = self.cell(e, "material")?;
            if let Some(tr) = enabled(e, "transom")? {
                let vt = v1 - tr.field("h")?.num()?;
                self.pane(11, [a, c, v0, vt], w, leaf)?;
                self.pane(11, [a, c, vt, v1], w, self.cell(tr, "glass")?)?;
                let uv = self.cell(tr, "material")?;
                self.block(16, [a, c, vt - 0.04, vt + 0.04, w, w + 0.07], "ftb", uv)?;
                let m = 0.5 * (a + c);
                self.block(
                    16,
                    [m - 0.025, m + 0.025, vt + 0.04, v1, w, w + 0.04],
                    "flr",
                    uv,
                )?;
            } else {
                self.pane(11, self.rect, w, leaf)?;
            }
        }
        if let Some(h) = enabled(e, "head")? {
            self.trim(17, h)?;
        }
        if let Some(st) = enabled(e, "step")? {
            self.trim(18, st)?;
        }
        Ok(())
    }

    fn shop(&mut self, e: &Value, wall: Material) -> Result<()> {
        self.reveals(wall, present(e.get("kick")?))?;
        let uv = self.cell(e, "material")?;
        if let Some(fr) = enabled(e, "frame")? {
            self.frame(fr, uv)?;
        } else {
            self.pane(11, self.rect, -self.depth, uv)?;
        }
        if let Some(k) = enabled(e, "kick")? {
            self.trim(19, k)?;
        }
        Ok(())
    }

    fn frame(&mut self, fr: &Value, glass: Cell) -> Result<()> {
        let [a, c, v0, v1] = self.rect;
        let fm = self.cell(fr, "material")?;
        let fw = fr.get_or("width", &Value::Num(0.065))?.num()?;
        let fd = fr.get_or("depth", &Value::Num(0.06))?.num()?;
        let back = -self.depth;
        let wf = back + fd;
        let ms = Value::list_or_empty(fr.get("mullions")?)?;
        let mut left = a;
        for m in ms {
            let right = m.num()?;
            self.pane(12, [left, right, v0, v1], back, glass)?;
            left = right;
        }
        self.pane(12, [left, c, v0, v1], back, glass)?;
        let (ai, ci, lo, hi) = (a + fw, c - fw, v0 + fw, v1 - fw);
        for r in [
            [a, ai, v0, v1],
            [ci, c, v0, v1],
            [ai, ci, hi, v1],
            [ai, ci, v0, lo],
        ] {
            self.pane(12, r, wf, fm)?;
        }
        if truthy(Some(fr.get_or("sides", &Value::Bool(true))?)) {
            let inner = [ai, ci, lo, hi];
            for (p, n) in inside(inner, back, wf) {
                self.quad(12, p, n, fm)?;
            }
            self.quad(12, bottom(inner, back, wf), UP, fm)?;
        }
        let wm = back + fd * 0.7;
        if truthy(fr.get("mullion")?) {
            let m = 0.5 * (a + c);
            self.pane(12, [m - 0.03, m + 0.03, lo, hi], wm, fm)?;
        }
        for v in ms {
            let m = v.num()?;
            let h = 0.5 * self.out.constants.field("BAND_MULLION_W")?.num()?;
            self.pane(12, [m - h, m + h, lo, hi], wf, fm)?;
        }
        if present(fr.get("transom")?) {
            let t = v0 + (v1 - v0) * fr.field("transom")?.num()?;
            self.pane(12, [ai, ci, t - 0.03, t + 0.03], wm, fm)?;
        }
        Ok(())
    }

    fn trim(&mut self, part: u8, t: &Value) -> Result<()> {
        let [a, c, v0, v1] = self.rect;
        let over = t.field("over")?.num()?;
        let (a, c) = (a - over, c + over);
        let h = t.field("h")?.num()?;
        let out = t.field("out")?.num()?;
        let uv = self.cell(t, "material")?;
        let (lo, hi, back, faces) = match part {
            13 => (v0 - h, v0, -self.depth, "ftblr"),
            14 => {
                if let Some(s) = enabled(t, "splay")? {
                    return self.jack_arch([a, c, v1, v1 + h], out, s.num()?, uv);
                }
                (v1, v1 + h, 0., "fblr")
            }
            17 => (v1, v1 + h, 0., "ftblr"),
            18 => (v0, v0 + h, -self.depth, "ftlr"),
            19 => (v0 - h, v0, -self.depth, "ftlr"),
            _ => return Err(RecordShape.at(0)),
        };
        self.block(part, [a, c, lo, hi, back, out], faces, uv)
    }
    fn jack_arch(&mut self, [a, c, v0, v1]: Rect, w: f64, splay: f64, uv: Cell) -> Result<()> {
        let (l, r) = (a - splay, c + splay);
        self.quad(
            15,
            [[a, v0, w], [c, v0, w], [r, v1, w], [l, v1, w]],
            FRONT,
            uv,
        )?;
        self.quad(
            15,
            [[l, v1, w], [r, v1, w], [r, v1, 0.], [l, v1, 0.]],
            UP,
            uv,
        )?;
        let h = v1 - v0;
        let n = fmath::hypot(h, splay);
        self.quad(
            15,
            [[a, v0, 0.], [a, v0, w], [l, v1, w], [l, v1, 0.]],
            [-h / n, -splay / n, 0.],
            uv,
        )?;
        self.quad(
            15,
            [[c, v0, w], [c, v0, 0.], [r, v1, 0.], [r, v1, w]],
            [h / n, -splay / n, 0.],
            uv,
        )
    }

    fn console(&mut self, uv: Cell) -> Result<()> {
        let [a, c, v0, v1] = self.rect;
        let mid = v1 - 0.3 * (v1 - v0);
        self.block(36, [a, c, mid, v1, 0., self.depth], "ftblr", uv)?;
        self.block(
            36,
            [a + 0.03, c - 0.03, v0, mid, 0., 0.55 * self.depth],
            "ftblr",
            uv,
        )
    }
    fn awning(&mut self, e: &Value) -> Result<()> {
        let [a, c, v0, v1] = self.rect;
        let d = self.depth;
        let val = e.get_or("valance", &Value::Num(0.2))?.num()?;
        let uv = self.cell(e, "material")?;
        let canopy = [[a, v0, d], [c, v0, d], [c, v1, 0.02], [a, v1, 0.02]];
        let valance = front([a, c, v0 - val, v0], d);
        for (pts, n) in [(canopy, [0., d, v1 - v0]), (valance, FRONT)] {
            self.out.quad(
                Tag {
                    part: 40,
                    ..self.tag
                },
                self.out.constant("MAT_DETAIL")?,
                self.seg,
                pts.to_vec(),
                n,
                uv.to_vec(),
                true,
            )?;
        }
        Ok(())
    }
    fn stoop(&mut self, e: &Value) -> Result<()> {
        let [a, c, v0, v1] = self.rect;
        let n = e.field("steps")?.num()?;
        if n.trunc() != n {
            return Err(RecordShape.at(0));
        }
        let d = self.depth;
        let r = (v1 - v0) / n;
        let t = d / n;
        let uv = self.cell(e, "material")?;
        for i in 0..count(n)? {
            let i = f64::from(i);
            self.block(
                37,
                [a, c, v0 + i * r, v0 + (i + 1.) * r, 0., d - i * t],
                "ftlr",
                uv,
            )?;
        }
        if let Some(rail) = enabled(e, "rail")? {
            self.tag.sub = 1;
            let uv = self.out.cell(rail.str()?)?;
            let h = 0.9;
            for u in [a + 0.02, c - 0.06] {
                let w = d - 0.5 * t;
                for [z, base] in [[w, v0 + r], [0.04, v1]] {
                    self.block(
                        37,
                        [u, u + 0.04, base, base + h, z - 0.02, z + 0.02],
                        "ftlr",
                        uv,
                    )?;
                }
                let (lo, hi) = (v0 + r + h, v1 + h);
                for (du, n) in [(0., LEFT), (0.04, RIGHT)] {
                    let x = u + du;
                    self.quad(
                        37,
                        [
                            [x, lo - 0.05, w],
                            [x, lo, w],
                            [x, hi, 0.04],
                            [x, hi - 0.05, 0.04],
                        ],
                        n,
                        uv,
                    )?;
                }
                self.quad(
                    37,
                    [
                        [u, lo, w],
                        [u + 0.04, lo, w],
                        [u + 0.04, hi, 0.04],
                        [u, hi, 0.04],
                    ],
                    UP,
                    uv,
                )?;
            }
        }
        Ok(())
    }

    fn shutter(&mut self, e: &Value) -> Result<()> {
        let [a, c, v0, v1] = self.rect;
        let d = self.depth;
        let uv = self.cell(e, "material")?;
        let base = 0.45 * d;
        self.block(38, [a, c, v0, v1, 0., base], "ftblr", uv)?;
        let rim = fmath::js_min(0.06, 0.18 * (c - a));
        let (l, r) = (a + rim, c - rim);
        for [x, y] in [[a, l], [r, c]] {
            self.block(38, [x, y, v0, v1, base, d], "flr", uv)?;
        }
        let vm = v0 + 0.46 * (v1 - v0);
        for [y0, y1] in [
            [v0, v0 + rim],
            [vm - rim / 2., vm + rim / 2.],
            [v1 - rim, v1],
        ] {
            self.block(38, [l, r, y0, y1, base, d], "ftb", uv)?;
        }
        for [y0, y1] in [[v0 + rim, vm - rim / 2.], [vm + rim / 2., v1 - rim]] {
            if e.field("style")?.str()? == "panel" {
                self.block(
                    38,
                    [
                        a + 1.7 * rim,
                        c - 1.7 * rim,
                        y0 + 0.7 * rim,
                        y1 - 0.7 * rim,
                        base,
                        base + 0.6 * (d - base),
                    ],
                    "ftblr",
                    uv,
                )?;
                continue;
            }
            let n = fmath::js_max(2., ((y1 - y0) / 0.11).trunc());
            let p = (y1 - y0) / n;
            for i in 0..count(n)? {
                let i = f64::from(i);
                let lo = y0 + i * p + 0.015;
                let hi = y0 + (i + 1.) * p;
                let ny = d - base;
                let nz = hi - lo;
                let k = fmath::hypot(ny, nz);
                self.quad(
                    38,
                    [[l, lo, d], [r, lo, d], [r, hi, base], [l, hi, base]],
                    [0., ny / k, nz / k],
                    uv,
                )?;
                self.quad(
                    38,
                    [[l, lo, base], [r, lo, base], [r, lo, d], [l, lo, d]],
                    DOWN,
                    uv,
                )?;
            }
        }
        Ok(())
    }
}
