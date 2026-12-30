//! Human console output only. The parent's stdout is reserved for the
//! server's unmodified listener marker, including its port and session ID.
use earth_launcher::{catalogs::Catalog, service::Event};
use std::io::Write;

pub(super) struct Status {
    catalog: Catalog,
    manual_start: bool,
    restarting: bool,
}

impl Status {
    pub(super) fn new(catalog: Catalog, manual_start: bool) -> Self {
        Self {
            catalog,
            manual_start,
            restarting: false,
        }
    }

    fn row(&self, out: &mut impl Write, value: &str) {
        let label = self
            .catalog
            .template("launcher.label.worldServer")
            .unwrap_or("—");
        // The dev console ignores closed terminals. Losing the display
        // must not tear down a live world or prevent a stop request.
        let _ = writeln!(out, "  {label:<14}{value}");
    }

    fn message(&self, out: &mut impl Write, key: &str) {
        self.row(out, &self.catalog.render(key, &[]));
    }

    pub(super) fn starting(&self, out: &mut impl Write) {
        self.message(out, "launcher.server.starting");
    }

    pub(super) fn notify(&mut self, out: &mut impl Write, event: Event<'_>) {
        match event {
            Event::Spawned(_) => {}
            Event::Phase(text) => self.row(out, text),
            Event::Restarting => {
                self.restarting = true;
                self.row(
                    out,
                    "restarting (asked from the game's settings page): the settings are read again",
                );
            }
            Event::Ready if self.restarting => self.message(out, "launcher.server.runningAgain"),
            Event::Ready => {
                self.message(out, "launcher.server.running");
                if !self.manual_start {
                    return;
                }
                let instruction = self.catalog.render("launcher.game.manualStart", &[]);
                let _ = writeln!(out, "\n  {instruction}");
            }
        }
    }

    pub(super) fn stopping(&self, out: &mut impl Write) {
        self.message(out, "launcher.server.stopping");
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use earth_launcher::entry::Options;

    fn console(manual: bool) -> Status {
        let options = Options {
            language: Some("pl-PL".into()),
            ..Default::default()
        };
        Status::new(Catalog::manual(&options, || None), manual)
    }

    #[test]
    fn direct_launch_does_not_request_a_second_game() {
        let mut out = Vec::new();
        let mut status = console(false);
        status.notify(&mut out, Event::Ready);
        let text = String::from_utf8(out).unwrap();
        assert!(text.starts_with("  Serwer świata"));
        assert_eq!(text.lines().count(), 1);
    }

    #[test]
    fn manual_instructions_are_only_for_first_readiness() {
        let mut out = Vec::new();
        let mut status = console(true);
        status.notify(&mut out, Event::Ready);
        let instruction = status.catalog.render("launcher.game.manualStart", &[]);
        assert_ne!(instruction, "—");
        assert!(String::from_utf8(out.clone())
            .unwrap()
            .contains(&instruction));
        out.clear();
        status.notify(&mut out, Event::Restarting);
        status.notify(&mut out, Event::Ready);
        let restart = String::from_utf8(out).unwrap();
        assert!(!restart.contains(&instruction));
        assert!(restart.contains(&status.catalog.render("launcher.server.runningAgain", &[])));
    }
}
