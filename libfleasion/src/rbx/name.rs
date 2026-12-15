//! The names of classes and properties, shared by every instance that uses
//! them

use std::borrow::Borrow;
use std::collections::HashSet;
use std::fmt;
use std::ops::Deref;
use std::sync::Arc;

/// A class or property name. Copies share one allocation, so a document
/// whose instances repeat the same names holds each of them once
///
/// It compares, orders and hashes as its text, and a map keyed by names is
/// looked up with a `&str`.
#[derive(Clone, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub struct Name(Arc<str>);

impl Name {
    pub fn new(text: &str) -> Self {
        return Self(Arc::from(text));
    }

    pub fn as_str(&self) -> &str {
        return &self.0;
    }
}

impl Deref for Name {
    type Target = str;

    fn deref(&self) -> &str {
        return &self.0;
    }
}

impl AsRef<str> for Name {
    fn as_ref(&self) -> &str {
        return &self.0;
    }
}

impl Borrow<str> for Name {
    fn borrow(&self) -> &str {
        return &self.0;
    }
}

impl fmt::Display for Name {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        return formatter.write_str(&self.0);
    }
}

impl fmt::Debug for Name {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        return fmt::Debug::fmt(&*self.0, formatter);
    }
}

impl From<&str> for Name {
    fn from(text: &str) -> Self {
        return Self::new(text);
    }
}

impl From<&String> for Name {
    fn from(text: &String) -> Self {
        return Self::new(text);
    }
}

impl From<String> for Name {
    fn from(text: String) -> Self {
        return Self(Arc::from(text));
    }
}

impl From<Name> for String {
    fn from(name: Name) -> Self {
        return name.0.as_ref().to_owned();
    }
}

impl PartialEq<str> for Name {
    fn eq(&self, other: &str) -> bool {
        return *self.0 == *other;
    }
}

impl PartialEq<&str> for Name {
    fn eq(&self, other: &&str) -> bool {
        return *self.0 == **other;
    }
}

impl PartialEq<String> for Name {
    fn eq(&self, other: &String) -> bool {
        return *self.0 == **other;
    }
}

impl PartialEq<Name> for str {
    fn eq(&self, other: &Name) -> bool {
        return *self == *other.0;
    }
}

impl PartialEq<Name> for &str {
    fn eq(&self, other: &Name) -> bool {
        return **self == *other.0;
    }
}

impl PartialEq<Name> for String {
    fn eq(&self, other: &Name) -> bool {
        return **self == *other.0;
    }
}

/// The names a reader has made so far, so the instances it reads share them
#[derive(Default)]
pub(crate) struct Names(HashSet<Name>);

impl Names {
    /// The name for some text, made on first use
    pub(crate) fn get(&mut self, text: &str) -> Name {
        if let Some(name) = self.0.get(text) {
            return name.clone();
        }
        let name = Name::new(text);
        self.0.insert(name.clone());
        return name;
    }
}
