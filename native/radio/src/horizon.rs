//! The 16-direction horizon (R1_PLAN 1.1, 3.1; slice S9).
//!
//! From a polar height grid that earthd samples from DEM tiles it already has (16 x 40 heights, log-spaced 100 m to
//! 40 km, cached tiles only): earth curvature with the 4/3 k-factor, smoothing, and ITU-R P.526 knife-edge loss.
//! Nothing in the game: no `castRayStatic` or `getTerrainHeight`.
