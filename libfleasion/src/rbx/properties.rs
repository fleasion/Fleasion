//! An instance's properties: a short list of named values, kept in name order

use std::fmt;
use std::ops::Index;
use std::slice;

use super::{Name, Variant};

/// An instance's properties by name, in name order
///
/// Instances hold about ten properties, so they live in one sorted list
/// rather than a tree, found by binary search. Its methods are those of a
/// map keyed by name, which is looked up with a `&str`.
#[derive(Clone, Default, PartialEq)]
pub struct Properties {
    entries: Vec<(Name, Variant)>,
}

impl Properties {
    pub const fn new() -> Self {
        return Self {
            entries: Vec::new(),
        };
    }

    /// Properties from entries already in name order, each name once, as a
    /// reader that sorted them itself has them
    pub(crate) fn from_sorted(entries: Vec<(Name, Variant)>) -> Self {
        debug_assert!(entries.windows(2).all(|pair| pair[0].0 < pair[1].0));
        return Self { entries };
    }

    pub fn len(&self) -> usize {
        return self.entries.len();
    }

    pub fn is_empty(&self) -> bool {
        return self.entries.is_empty();
    }

    /// Where a property is, or where it would go
    fn position(&self, name: &str) -> Result<usize, usize> {
        return self
            .entries
            .binary_search_by(|(key, _)| key.as_str().cmp(name));
    }

    pub fn get(&self, name: &str) -> Option<&Variant> {
        let index = self.position(name).ok()?;
        return Some(&self.entries[index].1);
    }

    pub fn get_mut(&mut self, name: &str) -> Option<&mut Variant> {
        let index = self.position(name).ok()?;
        return Some(&mut self.entries[index].1);
    }

    pub fn contains_key(&self, name: &str) -> bool {
        return self.position(name).is_ok();
    }

    /// Set a property, returning the value it replaced
    pub fn insert(&mut self, name: impl Into<Name>, value: Variant) -> Option<Variant> {
        let name = name.into();
        return match self.position(&name) {
            Ok(index) => Some(std::mem::replace(&mut self.entries[index].1, value)),
            Err(index) => {
                self.entries.insert(index, (name, value));
                None
            }
        };
    }

    /// Remove a property, returning its value
    pub fn remove(&mut self, name: &str) -> Option<Variant> {
        let index = self.position(name).ok()?;
        return Some(self.entries.remove(index).1);
    }

    /// Every property, in name order
    pub fn iter(&self) -> Iter<'_> {
        return Iter(self.entries.iter());
    }

    /// Every name, in order
    pub fn keys(&self) -> impl ExactSizeIterator<Item = &Name> + DoubleEndedIterator {
        return self.entries.iter().map(|(name, _)| name);
    }

    /// Every value, in name order
    pub fn values(&self) -> impl ExactSizeIterator<Item = &Variant> + DoubleEndedIterator {
        return self.entries.iter().map(|(_, value)| value);
    }

    /// Every value, in name order, to change in place
    pub fn values_mut(
        &mut self,
    ) -> impl ExactSizeIterator<Item = &mut Variant> + DoubleEndedIterator {
        return self.entries.iter_mut().map(|(_, value)| value);
    }
}

impl fmt::Debug for Properties {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        return formatter.debug_map().entries(self.iter()).finish();
    }
}

impl Index<&str> for Properties {
    type Output = Variant;

    /// The value of a property, which must be set
    fn index(&self, name: &str) -> &Variant {
        return self
            .get(name)
            .unwrap_or_else(|| panic!("no property named {name:?}"));
    }
}

/// Properties from named values in any order; of two with one name, the
/// later wins
impl<N: Into<Name>> FromIterator<(N, Variant)> for Properties {
    fn from_iter<I: IntoIterator<Item = (N, Variant)>>(iter: I) -> Self {
        let mut entries: Vec<(Name, Variant)> = iter
            .into_iter()
            .map(|(name, value)| (name.into(), value))
            .collect();

        // A stable sort keeps repeats in order, so the last of each is kept
        entries.sort_by(|a, b| a.0.cmp(&b.0));
        let mut kept: Vec<(Name, Variant)> = Vec::with_capacity(entries.len());
        for entry in entries {
            match kept.last_mut() {
                Some(last) if last.0 == entry.0 => *last = entry,
                _ => kept.push(entry),
            }
        }
        return Self { entries: kept };
    }
}

impl<N: Into<Name>> Extend<(N, Variant)> for Properties {
    fn extend<I: IntoIterator<Item = (N, Variant)>>(&mut self, iter: I) {
        for (name, value) in iter {
            self.insert(name, value);
        }
    }
}

impl<'a> IntoIterator for &'a Properties {
    type Item = (&'a Name, &'a Variant);
    type IntoIter = Iter<'a>;

    fn into_iter(self) -> Iter<'a> {
        return self.iter();
    }
}

/// The properties of an instance, in name order
#[derive(Clone, Debug)]
pub struct Iter<'a>(slice::Iter<'a, (Name, Variant)>);

impl<'a> Iterator for Iter<'a> {
    type Item = (&'a Name, &'a Variant);

    fn next(&mut self) -> Option<Self::Item> {
        return self.0.next().map(|(name, value)| (name, value));
    }

    fn size_hint(&self) -> (usize, Option<usize>) {
        return self.0.size_hint();
    }
}

impl DoubleEndedIterator for Iter<'_> {
    fn next_back(&mut self) -> Option<Self::Item> {
        return self.0.next_back().map(|(name, value)| (name, value));
    }
}

impl ExactSizeIterator for Iter<'_> {}
