//! Join the original terrain and the separately charted rock into one textured mesh.
type Uv = [f64; 2];
type Color = [u8; 4];
type Face = [i32; 3];

pub struct Surface<'a, T> {
    pub positions: &'a [[f64; 3]],
    pub normals: &'a [[T; 3]],
    pub photo: &'a [Uv],
    pub detail: &'a [Uv],
    pub planar: &'a [Uv],
}

pub struct Ground<'a> {
    pub vertices: &'a [i64],
    pub faces: &'a [Face],
}

pub struct Rock<'a> {
    /// Map compact rock vertices to the original surface.
    pub source: &'a [i64],
    /// A vertex can appear in more than one chart with different UVs.
    pub vertices: &'a [i64],
    pub faces: &'a [Face],
    pub chart: &'a [Uv],
    pub fade: &'a [Uv],
    pub colors: &'a [Color],
}

pub struct Mesh<T> {
    pub positions: Vec<[f64; 3]>,
    pub normals: Vec<[T; 3]>,
    pub tris: Vec<Face>,
    pub uvs: Vec<Uv>,
    pub uvs2: Vec<Uv>,
    pub tangent_uvs: Vec<Uv>,
    pub colors: Vec<Color>,
    pub tri_materials: Vec<i64>,
}

/// Append each face without changing winding. Validate in the local index
/// space before adding the offset, so negative rock IDs cannot alias ground.
fn append_faces(out: &mut Vec<Face>, faces: &[Face], count: usize, offset: i32) -> Option<()> {
    for &face in faces {
        if face.iter().any(|&id| id < 0 || id as usize >= count) {
            return None;
        }
        out.push(face.map(|id| id + offset));
    }
    Some(())
}

/// Allocate the final channels once. Copy ground in compact order, then
/// gather the rock attributes in chart order without flattening the seams.
pub fn join<T: Copy>(
    surface: Surface<'_, T>,
    ground: Ground<'_>,
    rock: Rock<'_>,
) -> Option<Mesh<T>> {
    let n = surface.positions.len();
    let count = ground.vertices.len().checked_add(rock.vertices.len())?;
    let faces = ground.faces.len().checked_add(rock.faces.len())?;
    if count > i32::MAX as usize
        || surface.normals.len() != n
        || surface.photo.len() != n
        || surface.detail.len() != n
        || surface.planar.len() != n
        || rock.vertices.len() != rock.chart.len()
        || rock.source.len() != rock.fade.len()
        || rock.source.len() != rock.colors.len()
    {
        return None;
    }
    let mut mesh = Mesh {
        positions: Vec::with_capacity(count),
        normals: Vec::with_capacity(count),
        tris: Vec::with_capacity(faces),
        uvs: Vec::with_capacity(count),
        uvs2: Vec::with_capacity(count),
        tangent_uvs: Vec::with_capacity(count),
        colors: Vec::with_capacity(count),
        tri_materials: Vec::with_capacity(faces),
    };
    for &id in ground.vertices {
        let i = usize::try_from(id).ok()?;
        mesh.positions.push(*surface.positions.get(i)?);
        mesh.normals.push(surface.normals[i]);
        mesh.uvs.push(surface.photo[i]);
        mesh.uvs2.push(surface.detail[i]);
        mesh.tangent_uvs.push(surface.planar[i]);
        mesh.colors.push([255; 4]);
    }
    for (&id, &uv) in rock.vertices.iter().zip(rock.chart) {
        let k = usize::try_from(id).ok()?;
        let i = usize::try_from(*rock.source.get(k)?).ok()?;
        mesh.positions.push(*surface.positions.get(i)?);
        mesh.normals.push(surface.normals[i]);
        mesh.uvs.push(uv);
        mesh.uvs2.push(rock.fade[k]);
        mesh.tangent_uvs.push(uv);
        mesh.colors.push(rock.colors[k]);
    }
    append_faces(&mut mesh.tris, ground.faces, ground.vertices.len(), 0)?;
    append_faces(
        &mut mesh.tris,
        rock.faces,
        rock.vertices.len(),
        ground.vertices.len() as i32,
    )?;
    mesh.tri_materials.resize(ground.faces.len(), 0);
    mesh.tri_materials.resize(faces, 1);
    Some(mesh)
}

#[cfg(test)]
mod tests {
    use super::*;
    fn sample() -> (Surface<'static, f32>, Ground<'static>, Rock<'static>) {
        (
            Surface {
                positions: &[[0.; 3], [1.; 3], [2.; 3]],
                normals: &[[1., 0., 0.], [0., 1., 0.], [0., 0., 1.]],
                photo: &[[0.; 2]; 3],
                detail: &[[1.; 2]; 3],
                planar: &[[2.; 2]; 3],
            },
            Ground {
                vertices: &[0, 1, 2],
                faces: &[[2, 1, 0]],
            },
            Rock {
                source: &[2, 0, 1],
                vertices: &[0, 0, 1, 2],
                faces: &[[0, 2, 3], [1, 3, 2]],
                chart: &[[3.; 2], [4.; 2], [5.; 2], [6.; 2]],
                fade: &[[0.3, 0.5]; 3],
                colors: &[[33; 4], [44; 4], [55; 4]],
            },
        )
    }
    #[test]
    fn separate_chart_corners_preserve_attributes() {
        let (s, g, r) = sample();
        let mesh = join(s, g, r).unwrap();
        assert_eq!(mesh.positions[3..5], [[2.; 3]; 2]);
        assert_eq!(mesh.normals[3..5], [[0., 0., 1.]; 2]);
        assert_eq!(mesh.uvs[3..5], [[3.; 2], [4.; 2]]);
        assert_eq!(mesh.colors[2..5], [[255; 4], [33; 4], [33; 4]]);
        assert_eq!(mesh.uvs2[3..5], [[0.3, 0.5]; 2]);
        assert_eq!(mesh.tangent_uvs[2..5], [[2.; 2], [3.; 2], [4.; 2]]);
    }
    #[test]
    fn offset_keeps_winding_and_material_order() {
        let (s, g, r) = sample();
        let m = join(s, g, r).unwrap();
        assert_eq!(m.tris, [[2, 1, 0], [3, 5, 6], [4, 6, 5]]);
        assert_eq!(m.tri_materials, [0, 1, 1]);
    }
    #[test]
    fn invalid_corners_cannot_cross_groups() {
        for i in [-1, 4, i32::MAX] {
            let (s, g, mut r) = sample();
            let faces = [[i, 1, 2]];
            r.faces = &faces;
            assert!(join(s, g, r).is_none());
        }
    }
    #[test]
    fn rejects_misaligned_channels_and_unknown_sources() {
        let (mut s, g, r) = sample();
        s.planar = &[];
        assert!(join(s, g, r).is_none());
        let (s, g, mut r) = sample();
        r.source = &[0, 1, 3];
        assert!(join(s, g, r).is_none());
    }
}
