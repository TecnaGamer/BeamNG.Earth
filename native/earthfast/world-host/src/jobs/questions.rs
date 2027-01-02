//! What a running job asks the host for: files that the host brings into the
//! cache. The worker goes on when it hears that they are there.
//!   worker: {"n": 7, "ask": 3, "what": "files", "archive": "cells", "keys": [[14, 8655, 5601]]}
//!   host:   {"n": 7, "answer": 3, "ok": true} or {.., "ok": false, "why": "timed out"}
use super::{whole, Message};
use serde_json::{json, Value};

/// The most in one question, and the most questions at a time (jobworker.py).
const KEYS: usize = 64;
const OPEN: usize = 16;

/// Zoom, x and y.
pub type Key = (u8, u32, u32);

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Reply {
    Waiting,
    /// There is a file for each of them now, empty if it has no content.
    Ready,
    /// They will not come: the job cannot be done.
    Failed(String),
}

/// Files on their way. Dropped when nobody wants them any more.
pub trait Order: Send {
    /// Asked about fifty times a second. It must not wait.
    fn state(&mut self) -> Reply;
}

/// Where the files of a job come from.
pub trait Supply: Send + Sync {
    fn order(&self, archive: &str, keys: &[Key]) -> Box<dyn Order>;
    /// What a new worker says of its map cells: {"build": ..}, {"refused": why} or null.
    fn hello(&self, _cells: &Value) {}
    /// And the name of the road tags' build that it reads, or null.
    fn tags(&self, _build: &Value) {}
}

/// Without a source.
struct Nothing;
impl Order for Nothing {
    fn state(&mut self) -> Reply {
        Reply::Failed("this server brings no files".into())
    }
}

/// The files from `supply`, if there is one.
pub(crate) fn order(supply: Option<&dyn Supply>, archive: &str, keys: &[Key]) -> Box<dyn Order> {
    match supply {
        Some(supply) => supply.order(archive, keys),
        None => Box::new(Nothing),
    }
}

/// The questions of one job.
#[derive(Default)]
pub(super) struct Questions(Vec<(u64, Box<dyn Order>)>);

impl Questions {
    pub fn is_empty(&self) -> bool {
        self.0.is_empty()
    }

    /// `asked` counts the questions of this worker. Err: against the rules.
    pub fn hear(
        &mut self,
        head: &Message,
        n: u64,
        asked: &mut u64,
        supply: Option<&dyn Supply>,
    ) -> Result<(), String> {
        let key = |key: &Value| {
            let [z, x, y] = key.as_array()?.as_slice() else {
                return None;
            };
            let z = u8::try_from(z.as_u64()?).ok().filter(|z| *z <= 16)?;
            let on_map = |v: &Value| u32::try_from(v.as_u64()?).ok().filter(|v| v >> z == 0);
            Some((z, on_map(x)?, on_map(y)?))
        };
        let read = || {
            let archive = head.get("archive")?.as_str()?;
            let keys = head.get("keys")?.as_array()?;
            let sound = head.len() == 5
                && whole(head, "n")? == n
                && whole(head, "ask")? == *asked + 1
                && head.get("what")? == "files"
                && (1..=KEYS).contains(&keys.len())
                && self.0.len() < OPEN;
            let keys = keys.iter().map(key).collect::<Option<Vec<_>>>()?;
            sound.then_some((archive, keys))
        };
        let Some((archive, keys)) = read() else {
            let head: String = Value::Object(head.clone()).to_string();
            return Err(format!("a wrong question: {head:.200}"));
        };
        *asked += 1;
        self.0.push((*asked, order(supply, archive, &keys)));
        Ok(())
    }

    /// The answers that are ready, and why files will not come.
    pub fn answers(&mut self, n: u64) -> (Vec<Value>, Option<String>) {
        let (mut out, mut failed) = (Vec::new(), None);
        self.0.retain_mut(|(ask, order)| {
            let mut head = json!({"n": n, "answer": ask, "ok": true});
            match order.state() {
                Reply::Waiting => return true,
                Reply::Ready => {}
                Reply::Failed(why) => {
                    head["ok"] = false.into();
                    head["why"] = why.chars().take(200).collect::<String>().into();
                    failed.get_or_insert(why);
                }
            }
            out.push(head);
            false
        });
        (out, failed)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn question() -> Value {
        json!({"n": 7, "ask": 1, "what": "files", "archive": "cells", "keys": [[14, 1, 16383]]})
    }

    fn hear(head: &Value) -> Result<(), String> {
        let head = head.as_object().unwrap();
        Questions::default().hear(head, 7, &mut 0, None)
    }

    #[test]
    fn a_question_against_the_rules_is_refused() {
        assert_eq!(hear(&question()), Ok(()));
        let keys = |n: usize| json!(vec![[14, 1, 1]; n]);
        for (name, value) in [
            ("n", json!(6)),
            ("ask", json!(0)),
            ("ask", json!(2)),
            ("ask", json!(1.5)),
            ("what", json!("folders")),
            ("archive", json!(1)),
            ("keys", keys(0)),
            ("keys", keys(65)),
            ("keys", json!([[14, 1]])),
            ("keys", json!([[14, 1, 1, 1]])),
            ("keys", json!([[14, 16384, 1]])),
            ("keys", json!([[14, 1, -1]])),
            ("keys", json!([[17, 1, 1]])),
            ("keys", json!([[14, 1, 1], "x"])),
            ("more", json!(1)),
        ] {
            let mut head = question();
            head[name] = value;
            let said = hear(&head).unwrap_err();
            assert!(said.starts_with("a wrong question: {"), "{said}");
        }
        let mut most = question();
        most["keys"] = keys(64);
        assert_eq!(hear(&most), Ok(()));
    }

    #[test]
    fn sixteen_questions_at_a_time() {
        struct Later;
        impl Order for Later {
            fn state(&mut self) -> Reply {
                Reply::Waiting
            }
        }
        impl Supply for Later {
            fn order(&self, _: &str, _: &[Key]) -> Box<dyn Order> {
                Box::new(Later)
            }
        }
        let (mut questions, mut asked, mut head) = (Questions::default(), 0, question());
        for n in 1..=17 {
            head["ask"] = n.into();
            let said = questions.hear(head.as_object().unwrap(), 7, &mut asked, Some(&Later));
            assert_eq!(said.is_ok(), n <= 16);
        }
        assert_eq!(questions.answers(7), (vec![], None));
    }

    #[test]
    fn without_a_source_no_file_comes() {
        let (mut questions, mut asked) = (Questions::default(), 0);
        let head = question();
        questions
            .hear(head.as_object().unwrap(), 7, &mut asked, None)
            .unwrap();
        assert!(!questions.is_empty());
        let why = "this server brings no files";
        let answer = json!({"n": 7, "answer": 1, "ok": false, "why": why});
        assert_eq!(questions.answers(7), (vec![answer], Some(why.into())));
        assert!(questions.is_empty());
    }
}
