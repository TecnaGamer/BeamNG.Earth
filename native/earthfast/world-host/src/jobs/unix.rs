//! The worker is one process here: no loader stands before it.
use std::process::{Child, Command};

pub fn prepare(_: &mut Command) {}

pub struct Group;

impl Group {
    pub fn new(_: &Child) -> Self {
        Self
    }

    /// Another process could not be ended with certainty.
    pub fn attach(&self, child: &Child, pid: u32) -> Result<(), String> {
        if pid == child.id() {
            return Ok(());
        }
        Err(format!("process {} started another one, {pid}", child.id()))
    }

    pub fn terminate(&self) {}

    pub fn gone(&self) -> bool {
        true
    }
}
