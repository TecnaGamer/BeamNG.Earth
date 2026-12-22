//! CPU encoder for the standalone launcher. Build the exact production kernels
//! without linking the Python adapter or initializing the world server.
#[path = "../../earthfast/src/dm/ops.rs"]
mod dm;
#[path = "../../earthfast/src/texdds.rs"]
// The game renderer also uses the scalar and linear mip encoders.
#[allow(dead_code)]
mod texdds;

pub use texdds::{encode_files, encode_source, FileJob, TEXDDS_ID};

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    #[test]
    fn file_batch_and_single_source_agree_even_after_a_failed_job() {
        let mut source = Vec::new();
        {
            let mut encoder = png::Encoder::new(&mut source, 8, 8);
            encoder.set_color(png::ColorType::Rgb);
            let mut writer = encoder.write_header().unwrap();
            writer.write_image_data(&[97; 8 * 8 * 3]).unwrap();
        }
        let dir = std::env::temp_dir().join(format!("earth-texdds-{}", std::process::id()));
        fs::create_dir(&dir).unwrap();
        let src = dir.join("source.png");
        let dst = dir.join("nested/file.dds");
        fs::write(&src, &source).unwrap();
        let job = |format: &str| {
            (
                src.to_string_lossy().into_owned(),
                dst.to_string_lossy().into_owned(),
                format.to_owned(),
                "color".into(),
                String::new(),
            )
        };
        let errors = encode_files(&[job("invalid"), job("BC7_SRGB")], 4);
        assert!(!errors[0].is_empty());
        assert_eq!(errors[1], "");
        let bytes =
            encode_source(source, "BC7_SRGB".into(), "color".into(), String::new(), 1).unwrap();
        assert_eq!(&bytes[..4], b"DDS ");
        assert_eq!(bytes, fs::read(&dst).unwrap());
        assert!(!dst.with_extension("dds.tmp").exists());
        fs::remove_dir_all(dir).unwrap();
    }
}

#[path = "../../earthfast/src/textureinstall/core.rs"]
mod install;
mod manifest;
#[path = "../../earthfast/src/textureplan/core.rs"]
mod plan;
mod stage;
#[path = "../../earthfast/src/texturestamp/core.rs"]
mod stamp;
#[path = "../../earthfast/src/texture_output.rs"]
mod texture_output;
pub use stage::{prepare, Summary};

mod activation;
mod tree;
mod update;
pub use update::{install_mod, install_while, Status};
