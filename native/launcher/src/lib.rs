//! Launcher logic shared by the source and packaged startup paths.
//! The caller supplies the platform's clock, process actions and UI.
pub mod app_paths;
#[cfg(unix)] // (only the native Linux start asks)
pub mod shader_stamp;
pub mod steam;
