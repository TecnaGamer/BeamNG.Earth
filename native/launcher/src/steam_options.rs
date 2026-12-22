//! Steam text VDF for game launch settings. A flat arena avoids recursive
//! parsing, traversal and destruction. Order comes only from the field list.
use std::{borrow::Cow, collections::HashMap, fs, path::PathBuf};

pub enum Value {
    Text(String),
    Object(usize),
}
pub type Object = Vec<(Option<String>, Value)>;
pub struct Tree(pub Vec<Object>);
#[derive(Default)]
struct Frame {
    fields: Object,
    index: HashMap<Option<String>, usize>,
    key: Option<String>,
}
impl Frame {
    fn put(&mut self, value: Value) {
        let key = self.key.take();
        if let Some(&pos) = self.index.get(&key) {
            self.fields[pos].1 = value;
        } else {
            self.index.insert(key.clone(), self.fields.len());
            self.fields.push((key, value));
        }
    }
}
fn space(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}

/// Strip comments preceded by whitespace, just as the old reader did,
/// including inside quoted strings. Borrow comment-free files.
fn comments(text: &str) -> Cow<'_, str> {
    let mut parts = String::new();
    let mut start = 0;
    for (pos, _) in text.match_indices("//") {
        if pos < start || pos > 0 && !text[..pos].ends_with(space) {
            continue;
        }
        parts.push_str(&text[start..pos]);
        start = pos + text[pos..].find('\n').unwrap_or(text.len() - pos);
    }
    if start == 0 {
        Cow::Borrowed(text)
    } else {
        parts.push_str(&text[start..]);
        Cow::Owned(parts)
    }
}

fn quoted(text: &str) -> Option<(String, &str)> {
    let mut chars = text.chars();
    let mut out = String::new();
    while let Some(c) = chars.next() {
        match c {
            '"' => return Some((out, chars.as_str())),
            '\\' => match chars.next()? {
                '\n' => return None,
                c => out.push(c),
            },
            _ => out.push(c),
        }
    }
    None
}

#[derive(Debug, PartialEq, Eq)]
pub struct UnmatchedClose;

pub fn parse(text: &str) -> Result<Tree, UnmatchedClose> {
    let clean = comments(text);
    let mut rest = clean.as_ref();
    let mut stack = Vec::new();
    let mut cur = Frame::default();
    let mut nodes = Vec::new();
    while let Some(pos) = rest.find(['"', '{', '}']) {
        let token = rest.as_bytes()[pos];
        rest = &rest[pos + 1..];
        match token {
            b'{' => stack.push(std::mem::take(&mut cur)),
            b'}' => {
                let mut parent: Frame = stack.pop().ok_or(UnmatchedClose)?;
                parent.put(Value::Object(nodes.len()));
                nodes.push(cur.fields);
                cur = parent;
            }
            _ => {
                if let Some((s, tail)) = quoted(rest) {
                    rest = tail;
                    if cur.key.is_none() {
                        cur.key = Some(s);
                    } else {
                        cur.put(Value::Text(s));
                    }
                }
            }
        }
    }
    // A partial write may leave an unfinished child. Only completed
    // properties of the original root were visible to the previous reader.
    nodes.push(stack.into_iter().next().unwrap_or(cur).fields);
    Ok(Tree(nodes))
}

impl Tree {
    pub fn options(&self, appid: &str) -> Option<&Value> {
        let mut todo = vec![self.0.last()?.iter()];
        while let Some(it) = todo.last_mut() {
            let Some((key, value)) = it.next() else {
                todo.pop();
                continue;
            };
            if let Value::Object(child) = value {
                let node = &self.0[*child];
                if key.as_deref() == Some(appid) {
                    if let Some((_, value)) = node
                        .iter()
                        .find(|(name, _)| name.as_deref() == Some("LaunchOptions"))
                    {
                        return Some(value);
                    }
                }
                todo.push(node.iter());
            }
        }
        None
    }
}

pub enum Setting {
    Line(String),
    // Preserve the legacy string conversion for a malformed object value.
    Object(Tree, usize),
}

/// None means there was no readable config. A readable one without a
/// setting gives an empty string. Do not truncate large Steam configs.
pub fn lookup(roots: &[PathBuf], appid: &str) -> Result<Option<Setting>, UnmatchedClose> {
    let mut answer = None;
    for root in roots {
        for rel in ["config/config.vdf", "registry.vdf"] {
            let Ok(bytes) = fs::read(root.join(rel)) else {
                continue;
            };
            let text = String::from_utf8_lossy(&bytes);
            let text = if text.contains('\r') {
                Cow::Owned(text.replace("\r\n", "\n").replace('\r', "\n"))
            } else {
                text
            };
            let tree = parse(&text)?;
            match tree.options(appid) {
                Some(Value::Text(line)) if !line.is_empty() => {
                    return Ok(Some(Setting::Line(line.clone())))
                }
                Some(Value::Object(id)) if !tree.0[*id].is_empty() => {
                    let id = *id;
                    return Ok(Some(Setting::Object(tree, id)));
                }
                _ => answer = Some(Setting::Line(String::new())),
            }
        }
    }
    Ok(answer)
}

fn words(s: &str) -> Vec<String> {
    s.split(space)
        .filter(|v| !v.is_empty())
        .map(str::to_owned)
        .collect()
}

/// The wrapper prefix uses POSIX shlex quoting, without comments or
/// expansion. The game suffix keeps Windows paths literally.
fn prefix(s: &str) -> Option<Vec<String>> {
    let mut tokens = Vec::new();
    let mut word = String::new();
    let mut started = false;
    let mut quote = None;
    let mut chars = s.chars();
    while let Some(c) = chars.next() {
        if quote == Some(c) {
            quote = None;
            continue;
        }
        if quote == Some('\'') {
            word.push(c);
            continue;
        }
        if c == '\\' {
            let next = chars.next()?;
            if quote == Some('"') && !matches!(next, '"' | '\\') {
                word.push('\\');
            }
            word.push(next);
        } else if quote.is_none() && matches!(c, '\'' | '"') {
            quote = Some(c);
        } else if quote.is_none() && matches!(c, ' ' | '\n' | '\t' | '\r') {
            if started {
                tokens.push(std::mem::take(&mut word));
                started = false;
            }
            continue;
        } else {
            word.push(c);
        }
        started = true;
    }
    if started {
        tokens.push(word);
    }
    quote.is_none().then_some(tokens)
}

pub type Options = (Vec<(String, String)>, Vec<String>, Vec<String>);
pub fn split(line: &str) -> Options {
    let Some((pre, post)) = line.split_once("%command%") else {
        return (vec![], vec![], words(line));
    };
    let mut env = Vec::new();
    let mut wrapper = Vec::new();
    for token in prefix(pre).unwrap_or_else(|| words(pre)) {
        if let Some((name, value)) = token.split_once('=') {
            if !name.is_empty()
                && name.bytes().enumerate().all(|(i, b)| {
                    b == b'_' || b.is_ascii_alphabetic() || i > 0 && b.is_ascii_digit()
                })
            {
                env.push((name.to_owned(), value.to_owned()));
                continue;
            }
        }
        wrapper.push(token);
    }
    (env, wrapper, words(post))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn overwrite_keeps_position() {
        let tree=parse(r#""a" { "1" {"LaunchOptions" "old"} } "b" { "1" {"LaunchOptions" "second"} } "a" { "1" {"LaunchOptions" "last"} }"#).unwrap();
        assert!(matches!(tree.options("1"),Some(Value::Text(s)) if s=="last"));
    }
    #[test]
    fn nesting_uses_an_explicit_stack() {
        let text = format!("{}{}", r#""a" {"#.repeat(5000), "}".repeat(5000));
        assert!(parse(&text).unwrap().options("1").is_none());
    }
    #[test]
    fn keep_command_tail_literal() {
        let (env, wrap, args) = split(r#"MODE="test case" 'a wrapper' %command% -userpath C:\Me"#);
        assert_eq!(env, [("MODE".into(), "test case".into())]);
        assert_eq!(wrap, ["a wrapper"]);
        assert_eq!(args, ["-userpath", r"C:\Me"]);
    }
}
