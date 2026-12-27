//! Shared circular geometry for wall fills and the opening/detail writers.
use super::{
    elements_rect::{bottom, enabled, front, inside, Cell, Element, Quad, FRONT, UP},
    emit::Tag,
    geom2d::{Point, Rect},
    segments::Vec3,
    walls::Material,
};
use crate::{
    error::{
        Code::{RecordShape, RuleNonFinite},
        Result,
    },
    fmath::{self, js_max, js_min},
    value::{count, present, truthy, Value},
};
use std::f64::consts::PI;

pub(super) struct Arch {
    uc: f64,
    cy: f64,
    radius: f64,
    rise: f64,
    vs: f64,
    angles: Vec<f64>,
    arc: Vec<Point>,
}

impl Arch {
    pub(super) fn read(rect: Rect, ar: &Value) -> Result<Self> {
        Self::new(rect, ar.field("rise")?.num()?)
    }
    fn new([a, c, _, v1]: Rect, rise: f64) -> Result<Self> {
        let h = 0.5 * (c - a);
        let uc = 0.5 * (a + c);
        let radius = (h * h + rise * rise) / (2. * rise);
        let cy = v1 - radius;
        let vs = v1 - rise;
        let ta = fmath::atan2(vs - cy, h);
        let nh = js_max(2., ((0.5 * PI - ta) / (PI / 12.) - 1e-9).ceil().trunc());
        let mut angles = Vec::new();
        for i in 0..count(2. * nh + 1.)? {
            let t = PI - ta - (PI - 2. * ta) * f64::from(i) / (2. * nh);
            angles.push(t);
        }
        let arc = angles.iter().map(|&t| circle(uc, cy, radius, t)).collect();
        Ok(Self {
            uc,
            cy,
            radius,
            rise,
            vs,
            angles,
            arc,
        })
    }
    fn offset(&self, r: f64) -> Vec<Point> {
        self.angles
            .iter()
            .map(|&t| circle(self.uc, self.cy, r, t))
            .collect()
    }
    fn normal(&self, [[pu, pv], [qu, qv]]: [Point; 2], sign: f64, clamp_length: bool) -> Vec3 {
        let x = self.uc - 0.5 * (pu + qu);
        let y = self.cy - 0.5 * (pv + qv);
        let len = fmath::hypot(x, y);
        let len = if clamp_length { js_max(len, 1e-9) } else { len };
        [sign * x / len, sign * y / len, 0.]
    }
}

fn circle(uc: f64, cy: f64, radius: f64, t: f64) -> Point {
    [uc + radius * fmath::cos(t), cy + radius * fmath::sin(t)]
}

pub fn spandrels(rect @ [a, c, _, v1]: Rect, rise: f64) -> Result<[Vec<Point>; 2]> {
    let arc = Arch::new(rect, rise)?.arc;
    let m = arc.len() / 2;
    let mut left = vec![[a, v1]];
    let mut right = vec![[c, v1]];
    left.extend(arc.iter().take(m.saturating_add(1)));
    right.extend(arc.iter().skip(m));
    Ok([left, right])
}

fn edges(p: &[Point]) -> impl DoubleEndedIterator<Item = [Point; 2]> + ExactSizeIterator + '_ {
    p.iter().zip(p.iter().skip(1)).map(|(&a, &b)| [a, b])
}
fn side([[a, b], [c, d]]: [Point; 2], w: f64, z: f64) -> Quad {
    [[a, b, w], [a, b, z], [c, d, z], [c, d, w]]
}
fn band([p, q]: [Point; 2], [r, s]: [Point; 2], w: f64) -> Quad {
    [p, q, s, r].map(|[u, v]| [u, v, w])
}

impl Element<'_, '_> {
    fn polygon(&mut self, part: u8, sub: u8, p: Vec<Vec3>, uv: Vec<Point>) -> Result<()> {
        self.out.quad(
            Tag {
                part,
                sub,
                ..self.tag
            },
            self.out.constant("MAT_DETAIL")?,
            self.seg,
            p,
            FRONT,
            uv,
            false,
        )
    }
    fn bar(&mut self, part: u8, sub: u8, r: Rect, w: f64, uv: Cell) -> Result<()> {
        self.polygon(part, sub, front(r, w).to_vec(), uv.to_vec())
    }
    pub(super) fn arch_reveals(&mut self, g: &Arch, wall: Material, sill: bool) -> Result<()> {
        let [a, c, v0, _] = self.rect;
        let back = -self.depth;
        let jambs = inside([a, c, v0, g.vs], 0., back).into_iter().take(2);
        let top = edges(&g.arc).map(|edge| (side(edge, 0., back), g.normal(edge, 1., false)));
        let lower = (!sill).then(|| (bottom(self.rect, 0., back), UP));
        self.reveal_faces(wall, 1, jambs.chain(top).chain(lower))
    }
    pub(super) fn arch_pane(&mut self, g: &Arch, part: u8, cell: Cell) -> Result<()> {
        let [a, c, v0, v1] = self.rect;
        let [[s0, t0], _, [s1, t1], _] = cell;
        let pts: Vec<_> = [[a, v0], [c, v0]]
            .into_iter()
            .chain(g.arc.iter().rev().copied())
            .map(|[u, v]| [u, v, -self.depth])
            .collect();
        let uv = pts
            .iter()
            .map(|&[u, v, _]| {
                [
                    s0 + (u - a) / (c - a) * (s1 - s0),
                    t0 + (v - v0) / (v1 - v0) * (t1 - t0),
                ]
            })
            .collect();
        self.polygon(part, u8::from(part == 11), pts, uv)
    }

    // Both frames start with mapped glass, jambs, bottom and the curved strip.
    // Only the portal bottom extends across the full width.
    fn frame_front(
        &mut self,
        g: &Arch,
        part: u8,
        fw: f64,
        wf: f64,
        fm: Cell,
        glass: Cell,
    ) -> Result<Vec<Point>> {
        self.arch_pane(g, part, glass)?;
        let [a, c, v0, _] = self.rect;
        let (ai, ci) = (a + fw, c - fw);
        let (l, r) = if part == 23 { (a, c) } else { (ai, ci) };
        for rect in [[a, ai, v0, g.vs], [ci, c, v0, g.vs], [l, r, v0, v0 + fw]] {
            self.pane(part, rect, wf, fm)?;
        }
        let inner = g.offset(js_max(g.radius - fw, 1e-3));
        for (p, q) in edges(&g.arc).zip(edges(&inner)) {
            self.quad(part, band(p, q, wf), FRONT, fm)?;
        }
        Ok(inner)
    }
    pub(super) fn frame_arched(&mut self, g: &Arch, fr: &Value, glass: Cell) -> Result<()> {
        let [a, c, v0, _] = self.rect;
        let fm = self.cell(fr, "material")?;
        let fw = fr.get_or("width", &Value::Num(0.065))?.num()?;
        let fd = fr.get_or("depth", &Value::Num(0.06))?.num()?;
        let back = -self.depth;
        let wf = back + fd;
        let wm = back + fd * 0.7;
        let (ai, ci, lo) = (a + fw, c - fw, v0 + fw);
        let inner = self.frame_front(g, 25, fw, wf, fm, glass)?;
        if truthy(Some(fr.get_or("sides", &Value::Bool(true))?)) {
            let rect = [ai, ci, lo, g.vs];
            for (p, n) in inside(rect, back, wf).into_iter().take(2) {
                self.quad(25, p, n, fm)?;
            }
            self.quad(25, bottom(rect, back, wf), UP, fm)?;
            for edge in edges(&inner) {
                self.quad(25, side(edge, wf, back), g.normal(edge, 1., true), fm)?;
            }
        }
        if (g.rise >= 0.2 || present(fr.get("transom")?)) && g.vs - 0.03 > lo + 0.2 {
            self.bar(25, 1, [ai, ci, g.vs - 0.03, g.vs + 0.03], wm, fm)?;
        }
        if truthy(fr.get("mullion")?) {
            self.bar(25, 2, [g.uc - 0.03, g.uc + 0.03, lo, g.vs], wm, fm)?;
        }
        Ok(())
    }

    pub(super) fn archivolt(&mut self, g: &Arch, trim: &Value) -> Result<()> {
        let cm = self.cell(trim, "material")?;
        let out = trim.field("out")?.num()?;
        let outer = g.offset(g.radius + trim.field("h")?.num()?);
        for (p, q) in edges(&g.arc).zip(edges(&outer)) {
            self.quad(20, band(p, q, out), FRONT, cm)?;
            for (edge, sign) in [(p, 1.), (q, -1.)] {
                self.quad(20, side(edge, 0., out), g.normal(edge, sign, true), cm)?;
            }
        }
        // The two end caps use opposite chord directions.
        for rev in [false, true] {
            let mut pairs = edges(&g.arc).zip(edges(&outer));
            let pair = if rev { pairs.next_back() } else { pairs.next() };
            let (mut p, mut q) = pair.ok_or(RuleNonFinite.at(0))?;
            if rev {
                p.reverse();
                q.reverse();
            }
            let du = p[0][0] - p[1][0];
            let dv = p[0][1] - p[1][1];
            let len = js_max(fmath::hypot(du, dv), 1e-9);
            self.quad(
                20,
                side([p[0], q[0]], 0., out),
                [du / len, dv / len, 0.],
                cm,
            )?;
        }
        Ok(())
    }
    pub(super) fn portal(&mut self, e: &Value, wall: Material) -> Result<()> {
        let ar = e.field("arch")?;
        let g = Arch::read(self.rect, ar)?;
        self.arch_reveals(&g, wall, false)?;
        self.portal_infill(&g, e.field("frame")?, self.cell(e, "glass")?)?;
        self.voussoirs(&g, e.field("ring")?)?;
        if let Some(key) = enabled(ar, "key")? {
            self.keystone(&g, key)?;
        }
        Ok(())
    }

    fn portal_infill(&mut self, g: &Arch, fr: &Value, glass: Cell) -> Result<()> {
        let [a, c, v0, v1] = self.rect;
        let fm = self.cell(fr, "material")?;
        let fw = fr.field("width")?.num()?;
        let wf = -self.depth + 0.07;
        self.frame_front(g, 23, fw, wf, fm, glass)?;
        let chord = |x: f64| fmath::sqrt(js_max(g.radius * g.radius - x * x, 0.));
        let ytop = |u: f64| {
            if u > a && u < c {
                g.cy + chord(u - g.uc)
            } else {
                g.vs
            }
        };
        for m in fr.field("mullions")?.list()? {
            let m = m.num()?;
            let (l, r) = (m - 0.5 * fw, m + 0.5 * fw);
            let top = js_min(js_min(ytop(l), ytop(r)), v1) - 0.5 * fw;
            let sub = if l > a && r < c { 1 } else { 2 };
            if top > v0 + fw {
                self.bar(23, sub, [l, r, v0, top], wf, fm)?;
            }
        }
        for t in fr.field("transoms")?.list()? {
            let t = t.num()?;
            let (hw, sub) = if t <= g.vs {
                (0.5 * (c - a), 3)
            } else {
                (chord(t - g.cy), 4)
            };
            let (x0, x1) = (js_max(a, g.uc - hw) + fw, js_min(c, g.uc + hw) - fw);
            if x1 - x0 > 0.2 {
                self.bar(23, sub, [x0, x1, t - 0.5 * fw, t + 0.5 * fw], wf, fm)?;
            }
        }
        Ok(())
    }

    fn voussoirs(&mut self, g: &Arch, ring: &Value) -> Result<()> {
        let cm = self.cell(ring, "material")?;
        let h = ring.field("h")?.num()?;
        let n = ring.field("n")?.num()?;
        if n.trunc() != n {
            return Err(RecordShape.at(0));
        }
        let depth = ring.field("out")?.num()?;
        let &t0 = g.angles.first().ok_or(RuleNonFinite.at(0))?;
        let &t1 = g.angles.last().ok_or(RuleNonFinite.at(0))?;
        let jt = 0.005 / (g.radius + 0.5 * h);
        for j in 0..count(n)? {
            let j = f64::from(j);
            let pa = t0 + (t1 - t0) * j / n - if j > 0. { jt } else { 0. };
            let pb = t0 + (t1 - t0) * (j + 1.) / n + if j < n - 1. { jt } else { 0. };
            let parity = ((j - (n / 2.).floor()) % 2. + 2.) % 2.;
            let out = depth + if parity == 0. { 0.025 } else { 0. };
            let inner = [pa, pb].map(|t| circle(g.uc, g.cy, g.radius, t));
            let outer = [pa, pb].map(|t| circle(g.uc, g.cy, g.radius + h, t));
            self.quad(22, band(inner, outer, out), FRONT, cm)?;
            let pm = 0.5 * (pa + pb);
            for (edge, normal) in [
                (inner, [-fmath::cos(pm), -fmath::sin(pm), 0.]),
                (outer, [fmath::cos(pm), fmath::sin(pm), 0.]),
                ([inner[0], outer[0]], [-fmath::sin(pa), fmath::cos(pa), 0.]),
                ([inner[1], outer[1]], [fmath::sin(pb), -fmath::cos(pb), 0.]),
            ] {
                self.quad(22, side(edge, 0., out), normal, cm)?;
            }
        }
        Ok(())
    }

    pub(super) fn keystone(&mut self, g: &Arch, key: &Value) -> Result<()> {
        let hw = 0.5 * key.field("w")?.num()?;
        let base = self.rect[3] - 0.06;
        let h = key.field("h")?.num()?;
        let out = key.field("out")?.num()?;
        self.block(
            26,
            [g.uc - hw, g.uc + hw, base, base + h, 0., out],
            "ftblr",
            self.cell(key, "material")?,
        )
    }

    pub(super) fn surround(&mut self, sr: &Value, base: f64) -> Result<()> {
        let [a, c, v0, _] = self.rect;
        let cm = self.cell(sr, "material")?;
        let w = sr.field("w")?.num()?;
        let out = sr.field("out")?.num()?;
        let hh = sr.field("head")?.num()?;
        let ped = sr.field("ped")?.num()?;
        let (la, rc) = (a - 0.08 - w, c + 0.08 + w);
        self.block(27, [la, a - 0.08, v0 - 0.07, base, 0., out], "fblr", cm)?;
        self.block(27, [c + 0.08, rc, v0 - 0.07, base, 0., out], "fblr", cm)?;
        let (l, r, wp) = (la - 0.05, rc + 0.05, out + 0.03);
        let hb = base + hh;
        self.block(27, [l, r, base, hb, 0., wp], "ftblr", cm)?;
        if ped > 0. {
            let um = 0.5 * (l + r);
            let peak = [um, hb + ped];
            self.polygon(
                27,
                1,
                vec![[l, hb, wp], [r, hb, wp], [um, hb + ped, wp]],
                cm[..3].to_vec(),
            )?;
            let len = fmath::hypot(ped, um - l);
            for (edge, n) in [
                ([[l, hb], peak], [-ped / len, (um - l) / len, 0.]),
                ([peak, [r, hb]], [ped / len, (r - um) / len, 0.]),
            ] {
                self.out.quad(
                    Tag {
                        part: 27,
                        sub: 1,
                        ..self.tag
                    },
                    self.out.constant("MAT_DETAIL")?,
                    self.seg,
                    side(edge, 0., wp).to_vec(),
                    n,
                    cm.to_vec(),
                    false,
                )?;
            }
        }
        Ok(())
    }

    pub(super) fn hood(&mut self, hd: &Value) -> Result<()> {
        let [a, c, _, v1] = self.rect;
        let cm = self.cell(hd, "material")?;
        let out = hd.field("out")?.num()?;
        let rise = hd.field("rise")?.num()?;
        let (a, c) = (a - 0.1, c + 0.1);
        let base = v1 + 0.06;
        self.block(
            21,
            [a - 0.03, c + 0.03, v1, base, 0., out + 0.02],
            "ftblr",
            cm,
        )?;
        if hd.field("kind")?.str()? == "flat" {
            return self.block(21, [a, c, base, v1 + rise, 0., out], "ftblr", cm);
        }
        let (uc, radius, h) = (0.5 * (a + c), 0.5 * (c - a), rise - 0.06);
        // linspace(0, PI, 17) pins the final sample to PI.
        let p: Vec<_> = (0..=16)
            .map(|i| {
                let t = if i == 16 {
                    PI
                } else {
                    f64::from(i) * ((PI - 0.) / 16.) + 0.
                };
                [uc + radius * fmath::cos(t), base + h * fmath::sin(t)]
            })
            .collect();
        self.polygon(
            21,
            0,
            p.iter().map(|&[u, v]| [u, v, out]).collect(),
            vec![cm[0]; p.len()],
        )?;
        for edge @ [[pu, pv], [qu, qv]] in edges(&p) {
            let len = js_max(fmath::hypot(qv - pv, pu - qu), 1e-9);
            self.quad(
                21,
                side(edge, 0., out),
                [(qv - pv) / len, (pu - qu) / len, 0.],
                cm,
            )?;
        }
        if let Some(oc) = enabled(hd, "oculus")? {
            let r = 0.32 * js_min(radius, h);
            let cy = base + 0.45 * h;
            let q = (0..16)
                .map(|i| {
                    let t = f64::from(i) * ((2. * PI - 0.) / 16.) + 0.;
                    let [u, v] = circle(uc, cy, r, t);
                    [u, v, out + 0.004]
                })
                .collect();
            self.polygon(21, 0, q, vec![self.out.cell(oc.str()?)?[0]; 16])?;
        }
        Ok(())
    }

    pub(super) fn column(&mut self, e: &Value) -> Result<()> {
        let [a, c, vb, vt] = self.rect;
        let (r, uc) = (0.5 * (c - a), 0.5 * (a + c));
        let wc = e.field("gap")?.num()? + r;
        let cm = self.cell(e, "material")?;
        let bh = e.field("base")?.num()?;
        let ch = e.field("cap")?.num()?;
        let block = |writer: &mut Self, z0, z1| {
            let hw = 1.3 * r;
            writer.block(
                24,
                [uc - hw, uc + hw, z0, z1, wc - hw, wc + hw],
                "ftblr",
                cm,
            )?;
            writer.quad(
                24,
                front([uc - hw, uc + hw, z0, z1], wc - hw),
                [0., 0., -1.],
                cm,
            )
        };
        block(self, vb, vb + 0.45 * bh)?;
        let angle = |k: i32| 2. * PI * f64::from(k) / 12.;
        let point = |rad: f64, z, t| [uc + rad * fmath::cos(t), z, wc + rad * fmath::sin(t)];
        for (r0, r1, z0, z1) in [
            (1.15 * r, 1.05 * r, vb + 0.45 * bh, vb + bh),
            (r, 0.88 * r, vb + bh, vt - ch),
            (0.88 * r, 1.2 * r, vt - ch, vt - 0.4 * ch),
        ] {
            let sl = (r0 - r1) / js_max(z1 - z0, 1e-6);
            for (k, next) in (0..12).zip(1..=12) {
                let (p, q) = (angle(k), angle(next % 12));
                let m = if k < 11 { 0.5 * (p + q) } else { p + PI / 12. };
                self.quad(
                    24,
                    [
                        point(r0, z0, p),
                        point(r0, z0, q),
                        point(r1, z1, q),
                        point(r1, z1, p),
                    ],
                    [fmath::cos(m), sl, fmath::sin(m)],
                    cm,
                )?;
            }
        }
        block(self, vt - 0.4 * ch, vt)
    }
}
