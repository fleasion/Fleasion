//! Numbering the distinct shared strings of a document

use std::collections::HashMap;

/// Distinct shared strings, in order of first use. Many properties can hold
/// one large string, so its contents are only hashed the first time each
/// copy of it is seen
#[derive(Default)]
pub(super) struct SharedStrings<'a> {
    pub(super) strings: Vec<&'a [u8]>,
    by_address: HashMap<*const u8, u32>,
    by_contents: HashMap<&'a [u8], u32>,
}

impl<'a> SharedStrings<'a> {
    /// A string's place in the list, added if it isn't there yet
    pub(super) fn add(&mut self, bytes: &'a [u8]) -> u32 {
        return *self.by_address.entry(bytes.as_ptr()).or_insert_with(|| {
            *self.by_contents.entry(bytes).or_insert_with(|| {
                self.strings.push(bytes);
                (self.strings.len() - 1) as u32
            })
        });
    }

    /// The place of a string added before, or else of the empty string
    pub(super) fn index(&mut self, bytes: &[u8]) -> u32 {
        return match self.by_address.get(&bytes.as_ptr()) {
            Some(&index) => index,
            None => self.add(&[]),
        };
    }
}
