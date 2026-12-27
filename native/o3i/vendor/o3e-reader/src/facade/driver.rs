//! A building is returned only after all assignments and appends succeed.
use super::{
    emit::{Out, Tag},
    geom2d::Rect,
    ordinal,
    segments::{make_segments, Segment},
    shell::Shell,
    walls::{soup, span_mat, spandrels, zone_mat, Material, Strip, Wall},
};
use crate::{
    error::{Code::*, Result},
    streams::sum,
    value::{truthy, Value},
};

struct Target<'a> {
    element: &'a Value,
    rect: Rect,
    opening: bool,
    tag: Tag,
}
#[derive(Default)]
struct Assignments<'a> {
    targets: Vec<Target<'a>>,
    foreign: Vec<Rect>,
    spans: Vec<Strip<'a>>,
}
fn strip<'a>(tables: &Value, v: &'a Value, axis: &str) -> Result<Strip<'a>> {
    Ok(Strip {
        range: v.field(axis)?.pair()?,
        mat: Material::read(tables, v.field("material")?)?,
    })
}
fn etype(s: &str) -> Result<u8> {
    Ok(match s {
        "window" => 1,
        "balcony_door" => 2,
        "door" => 3,
        "shop" => 4,
        "shop_door" => 5,
        "portal" => 6,
        "column" => 7,
        "balconette" => 8,
        "console" => 9,
        "balcony" => 10,
        "oriel" => 11,
        "stoop" => 12,
        "shutter" => 13,
        "cornice" => 14,
        "band" => 15,
        "awning" => 16,
        _ => return Err(ElementType.at(0)),
    })
}
fn assign<'a>(layout: &'a Value, segs: &[Segment], out: &mut Out) -> Result<Vec<Assignments<'a>>> {
    let mut rows: Vec<_> = segs.iter().map(|_| Assignments::default()).collect();
    let openings = out.constants.field("OPENINGS")?.list()?;
    let cosine = out.constants.field("MATCH_COS")?.num()?;
    let tol = out.constants.field("PLANE_TOL")?.num()?;
    let mut work = 0;
    for (wall, w) in layout.field("walls")?.list()?.iter().enumerate() {
        let plane = w.field("plane")?;
        let [x, y] = plane.field("n")?.pair()?;
        let d = plane.field("d")?.num()?;
        let [a, b] = w.field("u")?.pair()?;
        let cand: Vec<_> = segs
            .iter()
            .enumerate()
            .filter(|(_, s)| {
                x * s.n[0] + y * s.n[1] > cosine && (d - s.d).abs() < tol && a < s.u1 && b > s.u0
            })
            .collect();
        let pick = |u: f64| {
            let mut best = None;
            for &(i, s) in &cand {
                if !(s.u0 - 1e-6 <= u && u <= s.u1 + 1e-6) {
                    continue;
                }
                let ki = (s.d - d).abs();
                if best.map_or(true, |(j, kb)| ki < kb || (ki == kb && i < j)) {
                    best = Some((i, ki));
                }
            }
            best.map(|(i, _)| i)
        };
        let spans = Value::list_or_empty(w.get("spans")?)?;
        let elements = w.field("elements")?.list()?;
        work = sum(
            work,
            super::extent(sum(spans.len(), elements.len())?, sum(1, cand.len())?)?,
        )?;
        if work > 1 << 19 {
            return Err(Budget.at(0));
        }
        for v in spans {
            let s = strip(out.tables, v, "u")?;
            if let Some(i) = pick(0.5 * (s.range[0] + s.range[1])) {
                rows.get_mut(i).ok_or(Count.at(0))?.spans.push(s);
            }
        }
        for (elem, e) in elements.iter().enumerate() {
            let kind = e.field("type")?.str()?;
            let etype = etype(kind)?;
            let [u0, u1] = e.field("u")?.pair()?;
            let [v0, v1] = e.field("v")?.pair()?;
            let Some(best) = pick(0.5 * (u0 + u1)) else {
                out.rejected = out.rejected.checked_add(1).ok_or(Count.at(0))?;
                continue;
            };
            let tag = Tag {
                seg: ordinal(best)?,
                wall: ordinal(wall)?,
                elem: ordinal(elem)?,
                etype,
                part: 0,
                sub: 0,
            };
            let rect = [u0, u1, v0, v1];
            let opening = openings.iter().any(|v| v.str() == Ok(kind));
            rows.get_mut(best).ok_or(Count.at(0))?.targets.push(Target {
                element: e,
                rect,
                opening,
                tag,
            });
            if opening {
                for &(i, _) in &cand {
                    if i != best {
                        rows.get_mut(i).ok_or(Count.at(0))?.foreign.push(rect);
                    }
                }
            }
        }
    }
    Ok(rows)
}

fn emit_element(out: &mut Out, seg: &Segment, target: &Target, mat: Material) -> Result<()> {
    #[cfg(feature = "r25-harness")]
    if out.element_parts == Some(&[]) {
        return Ok(()); // W frames still exercise the 5c stub.
    }
    super::elements_rect::emit(out, seg, target.tag, target.element, target.rect, mat)
}

pub fn expand_building<'a>(
    tables: &'a Value,
    layout: &Value,
    shell: &Shell,
    b: &'a Value,
    stone_repeat: [f64; 2],
) -> Result<(Out<'a>, Vec<Segment>)> {
    expand(Out::new(tables, b, stone_repeat)?, layout, shell)
}

pub(crate) fn expand<'a>(
    mut out: Out<'a>,
    layout: &Value,
    shell: &Shell,
) -> Result<(Out<'a>, Vec<Segment>)> {
    if shell.segs.len() != layout.field("walls")?.list()?.len() {
        return Err(RecordMismatch.at(0));
    }
    let segs = make_segments(&shell.segs)?;
    let tables = out.tables;
    let base = Material::read(tables, layout.field("wall_material")?)?;
    let zones = Value::list_or_empty(layout.get("wall_zones")?)?
        .iter()
        .map(|v| strip(tables, v, "v"))
        .collect::<Result<Vec<_>>>()?;
    let rows = assign(layout, &segs, &mut out)?;
    for (i, (seg, row)) in segs.iter().zip(rows).enumerate() {
        let mut holes = Vec::new();
        let mut fills = Vec::new();
        for t in row.targets {
            let [a, c, v0, v1] = t.rect;
            if (t.opening || t.tag.etype == 11)
                && !seg
                    .region
                    .rect_inside([a + 1e-3, c - 1e-3, v0 + 1e-3, v1 - 1e-3])
            {
                out.rejected = out.rejected.checked_add(1).ok_or(Count.at(0))?;
                continue;
            }
            let wt = span_mat(&row.spans, 0.5 * (a + c), base);
            emit_element(
                &mut out,
                seg,
                &t,
                zone_mat(&zones, 0.5 * (v0 + v1)).unwrap_or(wt),
            )?;
            if t.opening {
                holes.push(t.rect);
                if truthy(t.element.get("arch")?) {
                    let rise = t.element.field("arch")?.field("rise")?.num()?;
                    fills.extend(spandrels(t.rect, rise)?);
                }
            }
        }
        Wall {
            index: ordinal(i)?,
            seg,
            base,
            zones: &zones,
            spans: &row.spans,
        }
        .pieces(&mut out, holes, &row.foreign, &fills)?;
    }
    let wall = format!("{}{}", out.constant("WALL_PREFIX")?, base.key);
    soup(&mut out, 4, &wall, &shell.rest_wall, base.repeat)?;
    let roof = out.constant("MAT_ROOF")?;
    let rep = out.constants.field("ROOF_REPEAT")?.num()?;
    soup(&mut out, 5, roof, &shell.rest_roof, [rep, rep])?;
    Ok((out, segs))
}
