//! Own keys in wire order. Only dictionaries can be referenced by the codec.
#![deny(
    clippy::cast_possible_truncation,
    clippy::cast_sign_loss,
    clippy::cast_precision_loss
)]
use crate::error::{Code::RecordShape, Result};
use std::rc::Rc;

pub type Field = (Rc<str>, Value);
#[derive(Debug)]
pub enum Value {
    Null,
    Bool(bool),
    Num(f64),
    Str(Rc<str>),
    List(Vec<Value>),
    Dict(Rc<[Field]>),
}

pub fn truthy(v: Option<&Value>) -> bool {
    match v {
        None | Some(Value::Null) => false,
        Some(Value::Bool(b)) => *b,
        Some(Value::Num(x)) => *x != 0.,
        Some(Value::Str(s)) => !s.is_empty(),
        Some(Value::List(a)) => !a.is_empty(),
        Some(Value::Dict(a)) => !a.is_empty(),
    }
}
pub fn present(v: Option<&Value>) -> bool {
    !matches!(v, None | Some(Value::Null))
}
pub fn name(s: &str) -> Result<&str> {
    match s {
        "__proto__"
        | "constructor"
        | "toString"
        | "valueOf"
        | "hasOwnProperty"
        | "isPrototypeOf"
        | "propertyIsEnumerable"
        | "toLocaleString"
        | "__defineGetter__"
        | "__defineSetter__"
        | "__lookupGetter__"
        | "__lookupSetter__" => Err(RecordShape.at(0)),
        _ => Ok(s),
    }
}
impl Value {
    pub fn dict(&self) -> Result<&[Field]> {
        if let Self::Dict(d) = self {
            Ok(d)
        } else {
            Err(RecordShape.at(0))
        }
    }
    pub fn list(&self) -> Result<&[Value]> {
        if let Self::List(a) = self {
            Ok(a)
        } else {
            Err(RecordShape.at(0))
        }
    }
    pub fn str(&self) -> Result<&str> {
        if let Self::Str(s) = self {
            Ok(s)
        } else {
            Err(RecordShape.at(0))
        }
    }
    pub fn num(&self) -> Result<f64> {
        if let Self::Num(x) = self {
            if x.is_finite() {
                return Ok(*x);
            }
        }
        Err(RecordShape.at(0))
    }
    pub fn pair(&self) -> Result<[f64; 2]> {
        let [x, y] = self.list()? else {
            return Err(RecordShape.at(0));
        };
        Ok([x.num()?, y.num()?])
    }
    pub fn get(&self, key: &str) -> Result<Option<&Value>> {
        Ok(self
            .dict()?
            .iter()
            .find(|(k, _)| &**k == key)
            .map(|(_, v)| v))
    }
    pub fn field(&self, key: &str) -> Result<&Value> {
        self.get(key)?.ok_or(RecordShape.at(0))
    }
    pub fn get_or<'a>(&'a self, key: &str, default: &'a Value) -> Result<&'a Value> {
        Ok(self.get(key)?.unwrap_or(default))
    }
    pub fn list_or_empty(v: Option<&Self>) -> Result<&[Self]> {
        match v {
            None | Some(Self::Null) => Ok(&[]),
            Some(x) => x.list(),
        }
    }
    pub fn name_or<'a>(v: Option<&'a Self>, key: &'a str) -> Result<&'a str> {
        match v {
            None | Some(Self::Null) => Ok(key),
            Some(x) => match x.str()? {
                "" => Ok(key),
                s => name(s),
            },
        }
    }
}

/// Convert only at the point of iteration. Record counts require a separate
/// integer check before applying this rule to a computed bound.
#[allow(clippy::cast_possible_truncation, clippy::cast_sign_loss)]
pub fn count(n: f64) -> Result<u32> {
    if n.is_nan() || n <= 0. {
        return Ok(0);
    }
    if n > 4096. {
        return Err(crate::error::Code::RuleLimit.at(0));
    }
    Ok(n.ceil() as u32)
}
