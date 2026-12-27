//! Projecting elements in facade_expand.mjs append order.
use super::{
    elements_rect::{enabled, front, Cell, Element, Quad, DOWN, FRONT, UP},
    emit::Tag,
    geom2d::{sort_tuples, Point, Rect},
    segments::Vec3,
};
use crate::{
    error::{Code::WallMaterial, Result},
    fmath::{self, js_max, js_min, py_round},
    value::{count, name, truthy, Value},
};
use core::f64::consts::PI;

fn plan_pts(a: f64, c: f64, d: f64, shape: &str) -> Vec<Point> {
    match shape {
        "box" => vec![[a, 0.], [a, d], [c, d], [c, 0.]],
        "canted" => vec![[a, 0.], [a + d, d], [c - d, d], [c, 0.]],
        _ => {
            let (uc, h) = (0.5 * (a + c), 0.5 * (c - a));
            (0..=8)
                .map(|i| {
                    let angle = PI * f64::from(i) / 8.;
                    [uc - h * fmath::cos(angle), d * fmath::sin(angle)]
                })
                .collect()
        }
    }
}

struct Edge {
    p: Point,
    t: Point,
    n: Point,
    len: f64,
}

// Open outline. The two endpoints lie on the supporting wall.
fn edges(plan: &[Point]) -> impl Iterator<Item = Edge> + '_ {
    plan.iter().zip(plan.iter().skip(1)).filter_map(|(&p, &q)| {
        let (du, dw) = (q[0] - p[0], q[1] - p[1]);
        let len = fmath::hypot(du, dw);
        if len < 1e-6 {
            return None;
        }
        let t = [du / len, dw / len];
        Some(Edge {
            p,
            t,
            n: [-t[1], t[0]],
            len,
        })
    })
}

impl Edge {
    fn normal(&self) -> Vec3 {
        [self.n[0], 0., self.n[1]]
    }

    // The balcony starts at p itself. Evaluating at(0, v, 0) can lose a zero sign.
    fn fascia(&self, a: f64, b: f64) -> Quad {
        let [u, w] = self.p;
        let (x, y) = (u + self.t[0] * self.len, w + self.t[1] * self.len);
        [[u, a, w], [x, a, y], [x, b, y], [u, b, w]]
    }

    fn at(&self, s: f64, v: f64, inset: f64) -> Vec3 {
        [
            self.p[0] + self.t[0] * s - self.n[0] * inset,
            v,
            self.p[1] + self.t[1] * s - self.n[1] * inset,
        ]
    }

    fn panel(&self, [l, r, a, b]: Rect, inset: f64) -> Quad {
        [
            self.at(l, a, inset),
            self.at(r, a, inset),
            self.at(r, b, inset),
            self.at(l, b, inset),
        ]
    }
}

fn horizontal(plan: &[Point], v: f64) -> Vec<Vec3> {
    plan.iter().map(|&[u, w]| [u, v, w]).collect()
}

impl Element<'_, '_> {
    pub(super) fn balconette(&mut self, e: &Value) -> Result<()> {
        let [a, c, vb, vt] = self.rect;
        let d = self.depth;
        let uv = self.cell(e, "material")?;
        self.block(30, [a, c, vt - 0.04, vt, d - 0.045, d], "ftblr", uv)?;
        self.block(30, [a, c, vb, vb + 0.035, d - 0.035, d], "ftlr", uv)?;
        for [l, r] in [[a, a + 0.03], [c - 0.03, c]] {
            self.block(30, [l, r, vt - 0.04, vt, 0., d - 0.045], "tblr", uv)?;
            self.block(
                30,
                [
                    l,
                    r,
                    vb + 0.035,
                    vt - 0.04,
                    0.5 * d - 0.008,
                    0.5 * d + 0.008,
                ],
                "flr",
                uv,
            )?;
        }
        let spacing = e.field("spacing")?.num()?;
        let n = js_max(2., py_round((c - a) / spacing));
        for j in 0..count(n + 1.)? {
            let u = js_min(js_max(a + (c - a) * f64::from(j) / n, a + 0.008), c - 0.008);
            self.block(
                30,
                [
                    u - 0.008,
                    u + 0.008,
                    vb + 0.035,
                    vt - 0.04,
                    d - 0.03,
                    d - 0.014,
                ],
                "f",
                uv,
            )?;
        }
        Ok(())
    }

    fn lids(&mut self, part: u8, plan: &[Point], top: f64, base: f64, uv: Cell) -> Result<()> {
        for (v, n) in [(top, UP), (base, DOWN)] {
            self.out.quad(
                Tag { part, ..self.tag },
                self.out.constant("MAT_DETAIL")?,
                self.seg,
                horizontal(plan, v),
                n,
                vec![uv[0]; plan.len()],
                false,
            )?;
        }
        Ok(())
    }

    fn rail(&mut self, q: Quad, normal: Vec3, uv: Cell) -> Result<()> {
        self.out.quad(
            Tag {
                part: 31,
                ..self.tag
            },
            self.out.constant("MAT_DETAIL")?,
            self.seg,
            q.to_vec(),
            normal,
            uv.to_vec(),
            true,
        )
    }

    pub(super) fn balcony(&mut self, e: &Value) -> Result<()> {
        let [a, c, zb, z] = self.rect;
        let d = self.depth;
        let french = e
            .get("kind")?
            .map(Value::str)
            .transpose()?
            .unwrap_or("slab")
            == "french";
        let h = z + e
            .get("rail_h")?
            .map(Value::num)
            .transpose()?
            .unwrap_or(1.05);
        let rail = self.cell(e, "rail")?;
        let slab = self.cell(e, "material")?;
        if e.get("shape")?.map(Value::str).transpose()? == Some("round") {
            let plan = plan_pts(a, c, d, "round");
            self.lids(31, &plan, z, zb, slab)?;
            let inset = plan_pts(a + 0.03, c - 0.03, d - 0.03, "round");
            for (edge, r) in edges(&plan).zip(edges(&inset)) {
                self.quad(31, edge.fascia(zb, z), edge.normal(), slab)?;
                self.rail(r.fascia(z, h), r.normal(), rail)?;
            }
            return Ok(());
        }
        self.block(
            31,
            [a, c, zb, z + if french { 0.02 } else { 0. }, 0., d],
            "ftblr",
            slab,
        )?;
        if french {
            return self.rail(front([a, c, z + 0.02, h], d - 0.02), FRONT, rail);
        }
        let w = d - 0.03;
        self.rail(front([a, c, z, h], w), FRONT, rail)?;
        for (u, wa, wb, n) in [(a + 0.03, 0., w, -1.), (c - 0.03, w, 0., 1.)] {
            self.rail(
                [[u, z, wa], [u, z, wb], [u, h, wb], [u, h, wa]],
                [n, 0., 0.],
                rail,
            )?;
        }
        Ok(())
    }

    pub(super) fn oriel(&mut self, e: &Value) -> Result<()> {
        let [a, c, vb, vt] = self.rect;
        let shape = e.field("shape")?.str()?;
        let material = name(e.field("material")?.str()?)?;
        let repeat = self
            .out
            .tables
            .field("oriel_wall_repeat")?
            .get(material)?
            .ok_or(WallMaterial.at(0))?
            .pair()?;
        let oriel = Oriel {
            wall: format!("{}{}", self.out.constant("WALL_PREFIX")?, material),
            repeat,
            frame: self.cell(e, "frame")?,
            glass: e.field("glass")?.str()?,
            reveal: self.out.constants.field("ORIEL_REVEAL")?.num()?,
            is_round: shape == "round",
        };
        let cap = self.cell(e, "cap")?;
        let windows = e
            .get("windows")?
            .map(Value::list)
            .transpose()?
            .unwrap_or_default();
        let mut wins = windows
            .iter()
            .map(Value::pair)
            .collect::<Result<Vec<_>>>()?;
        // Every cut-bearing facet reads the same sorted copy.
        sort_tuples(&mut wins)?;
        let plan = plan_pts(a, c, self.depth, shape);
        for edge in edges(&plan) {
            oriel.facet(self, &edge, &wins)?;
        }
        let [ru, rv] = repeat;
        self.out.quad(
            Tag {
                part: 32,
                ..self.tag
            },
            &oriel.wall,
            self.seg,
            horizontal(&plan, vb),
            DOWN,
            plan.iter().map(|[u, w]| [u / ru, w / rv]).collect(),
            false,
        )?;
        let [co, ct] = self.out.constants.field("ORIEL_CAP")?.pair()?;
        let cp = plan_pts(a - co, c + co, self.depth + co, shape);
        self.lids(32, &cp, vt + ct, vt, cap)?;
        for edge in edges(&cp) {
            self.quad(
                32,
                edge.panel([0., edge.len, vt, vt + ct], 0.),
                edge.normal(),
                cap,
            )?;
        }
        Ok(())
    }

    pub(super) fn cornice(&mut self, e: &Value) -> Result<()> {
        let [a, c, v0, v1] = self.rect;
        let d = self.depth;
        let uv = self.cell(e, "material")?;
        let crown = js_min(0.13, 0.35 * (v1 - v0));
        let under = v1 - crown;
        let frieze = self
            .out
            .cell(e.get_or("frieze", e.field("material")?)?.str()?)?;
        self.block(33, [a, c, v0, under, 0., 0.035], "fblr", frieze)?;
        self.block(33, [a, c, v0, v0 + 0.035, 0.035, 0.06], "ftblr", uv)?;
        self.block(
            33,
            [a, c, under, under + 0.45 * crown, 0., 0.8 * d],
            "fblr",
            uv,
        )?;
        self.block(33, [a, c, under + 0.45 * crown, v1, 0., d], "ftblr", uv)?;
        let Some(br) = enabled(e, "brackets")? else {
            return Ok(());
        };
        let bw = br.field("width")?.num()?;
        let spacing = br.field("spacing")?.num()?;
        let n = js_max(1., py_round((c - a - bw) / spacing));
        let mut starts = Vec::new();
        // A non-finite unused bound is legal. Only an entered loop checks count.
        if c - a > bw {
            for i in 0..count(n + 1.)? {
                starts.push(a + f64::from(i) * (c - a - bw) / n);
            }
        }
        let bd = 0.72 * d;
        let low = v0 + 0.01;
        let profile = [
            [low, 0.035],
            [low, 0.08],
            [low + 0.5 * (under - low), 0.4 * bd],
            [under - 0.1 * (under - low), bd],
            [under, bd],
            [under, 0.035],
        ];
        let [p0, p1, p2, p3, p4, p5] = profile;
        for &x in &starts {
            for (u, nu) in [(x, -1.), (x + bw, 1.)] {
                for side in [[p0, p1, p4, p5], [p1, p2, p3, p4]] {
                    self.quad(34, side.map(|[v, w]| [u, v, w]), [nu, 0., 0.], uv)?;
                }
            }
            for ([va, wa], [vb, wb]) in [(p1, p2), (p2, p3), (p3, p4)] {
                let k = fmath::hypot(vb - va, wb - wa);
                self.quad(
                    34,
                    [[x, va, wa], [x + bw, va, wa], [x + bw, vb, wb], [x, vb, wb]],
                    [0., -(wb - wa) / k, (vb - va) / k],
                    uv,
                )?;
            }
        }
        if truthy(e.get("dentils")?) {
            for (x0, x1) in starts.iter().zip(starts.iter().skip(1)) {
                let (gap0, gap1) = (x0 + bw + 0.05, x1 - 0.05);
                let m = ((gap1 - gap0 + 0.07) / 0.16).trunc();
                for j in 0..count(m)? {
                    let u = gap0 + 0.5 * (gap1 - gap0 - (m * 0.16 - 0.07)) + f64::from(j) * 0.16;
                    self.block(
                        35,
                        [u, u + 0.09, under - 0.08, under, 0.035, 0.1],
                        "fblr",
                        uv,
                    )?;
                }
            }
        }
        Ok(())
    }
}

struct Oriel<'a> {
    wall: String,
    repeat: Point,
    frame: Cell,
    glass: &'a str,
    reveal: f64,
    is_round: bool,
}

impl Oriel<'_> {
    fn wall_quad(&self, el: &mut Element, edge: &Edge, rect: Rect) -> Result<()> {
        let [l, r, a, b] = rect;
        if r - l < 1e-4 || b - a < 1e-4 {
            return Ok(());
        }
        let [ru, rv] = self.repeat;
        let uv = [[l, a], [r, a], [r, b], [l, b]].map(|[s, v]| [s / ru, v / rv]);
        el.out.quad(
            Tag { part: 32, ..el.tag },
            &self.wall,
            el.seg,
            edge.panel(rect, 0.).to_vec(),
            edge.normal(),
            uv.to_vec(),
            false,
        )
    }

    fn facet(&self, el: &mut Element, edge: &Edge, wins: &[Point]) -> Result<()> {
        let [_, _, vb, vt] = el.rect;
        let len = edge.len;
        let (l, r) = if self.is_round || len < 0.7 {
            (0., len)
        } else {
            let s = js_max(0.15, 0.5 * (len - 1.6));
            (s, len - s)
        };
        let cuts = if self.is_round || len >= 0.7 {
            wins
        } else {
            &[]
        };
        let mut prev = vb;
        for &[a, b] in cuts {
            self.wall_quad(el, edge, [0., len, prev, a])?;
            if l > 0. {
                self.wall_quad(el, edge, [0., l, a, b])?;
                self.wall_quad(el, edge, [r, len, a, b])?;
            }
            prev = b;
            self.window(el, edge, [l, r, a, b])?;
        }
        self.wall_quad(el, edge, [0., len, prev, vt])
    }

    fn window(&self, el: &mut Element, edge: &Edge, rect: Rect) -> Result<()> {
        let [l, r, a, b] = rect;
        let [ru, rv] = self.repeat;
        let ins = if self.is_round {
            0.5 * self.reveal
        } else {
            self.reveal
        };
        let tag = Tag {
            part: 32,
            sub: 1,
            ..el.tag
        };
        let glass = el.out.cell(self.glass)?;
        el.out.quad(
            tag,
            el.out.constant("MAT_DETAIL")?,
            el.seg,
            edge.panel(rect, ins).to_vec(),
            edge.normal(),
            glass.to_vec(),
            false,
        )?;
        for (s, t, v, n) in [(l, r, b, DOWN), (r, l, a, UP)] {
            let q = [
                edge.at(s, v, 0.),
                edge.at(t, v, 0.),
                edge.at(t, v, ins),
                edge.at(s, v, ins),
            ];
            let uv = q.map(|[u, v, _]| [u / ru, v / rv]);
            el.out
                .quad(tag, &self.wall, el.seg, q.to_vec(), n, uv.to_vec(), false)?;
        }
        if l > 0. {
            for (s, sign) in [(l, 1.), (r, -1.)] {
                let q = [
                    edge.at(s, a, 0.),
                    edge.at(s, a, ins),
                    edge.at(s, b, ins),
                    edge.at(s, b, 0.),
                ];
                let uv = q.map(|[_, v, w]| [w / ru, v / rv]);
                let n = [sign * edge.t[0], 0., sign * edge.t[1]];
                el.out.quad(
                    Tag { part: 32, ..el.tag },
                    &self.wall,
                    el.seg,
                    q.to_vec(),
                    n,
                    uv.to_vec(),
                    false,
                )?;
            }
            for frame in [
                [l, l + 0.05, a, b],
                [r - 0.05, r, a, b],
                [l, r, a, a + 0.05],
                [l, r, b - 0.05, b],
            ] {
                el.quad(32, edge.panel(frame, ins - 0.03), edge.normal(), self.frame)?;
            }
        } else {
            let w = js_min(0.03, edge.len / 4.);
            for [u, v] in [[0., w], [edge.len - w, edge.len]] {
                el.quad(
                    32,
                    edge.panel([u, v, a, b], 0.005),
                    edge.normal(),
                    self.frame,
                )?;
            }
        }
        Ok(())
    }
}
