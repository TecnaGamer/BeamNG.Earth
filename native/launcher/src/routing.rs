//! Initial game routing. An explicitly selected direct launch bypasses
//! Steam entirely. The host keeps its native Linux process path.
#[derive(Debug, PartialEq, Eq)]
pub enum Route {
    WatchSteam,
    WindowsLauncher,
    Proton,
    Native,
}

pub fn route<E>(
    windows: bool,
    proton: bool,
    has_args: bool,
    own: bool,
    wine: impl FnOnce() -> Result<bool, E>,
) -> Result<Route, E> {
    Ok(if windows {
        if !has_args && !wine()? && !own {
            Route::WatchSteam
        } else {
            Route::WindowsLauncher
        }
    } else if proton {
        Route::Proton
    } else {
        Route::Native
    })
}

pub const GPU_NOTICE:&str=concat!(
    "(a Steam client is already running: it starts the game in its own environment, where the GPU ",
    "variables this app set do not reach it — quit Steam and start again for the direct start, or set ",
    "the variables on Steam itself)",
);

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn windows_steam_preserves_input_when_available() {
        assert_eq!(
            route::<()>(true, false, false, false, || Ok(false)),
            Ok(Route::WatchSteam)
        );
        assert_eq!(
            route::<()>(true, false, false, true, || Ok(false)),
            Ok(Route::WindowsLauncher)
        );
        assert_eq!(
            route::<()>(true, false, false, false, || Ok(true)),
            Ok(Route::WindowsLauncher)
        );
    }
    #[test]
    fn renderer_arguments_skip_wine_and_steam() {
        assert_eq!(
            route::<()>(true, false, true, false, || panic!()),
            Ok(Route::WindowsLauncher)
        );
    }
    #[test]
    fn native_and_proton_do_not_probe_wine() {
        assert_eq!(
            route::<()>(false, true, false, false, || panic!()),
            Ok(Route::Proton)
        );
        assert_eq!(
            route::<()>(false, false, false, false, || panic!()),
            Ok(Route::Native)
        );
    }
}
