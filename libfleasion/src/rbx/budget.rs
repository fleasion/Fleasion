//! A limit on the memory a document takes, as a small file can declare far
//! more instances and values than any machine has room for

use std::collections::{HashMap, HashSet};

use super::{Instance, Name, RbxError, Referent, Variant};

/// What reading a document of any size may take
const BASE: usize = 1 << 30;

/// What each byte of a document's file adds to [`BASE`]. The real places
/// tried take under 100 bytes of memory for each byte of their file
const PER_FILE_BYTE: usize = 1024;

/// What an instance takes without its properties. A growing map holds up to
/// three times its entries
pub(super) const INSTANCE_SIZE: usize = 3 * size_of::<(Referent, Instance)>();

/// What a property's value takes, besides the text or data it holds
pub(super) const VALUE_SIZE: usize = size_of::<(Name, Variant)>();

/// How much memory reading a document may still take. Counted by estimates,
/// so what it really takes can be about twice as much
pub(super) struct Budget {
    limit: usize,
    used: usize,
}

impl Budget {
    /// The budget for a file of `size` bytes, as it was before unpacking
    pub(super) const fn for_file(size: usize) -> Self {
        Self {
            limit: BASE.saturating_add(size.saturating_mul(PER_FILE_BYTE)),
            used: 0,
        }
    }

    /// Take `count` items of `size` bytes from the budget. To be called
    /// before allocating them
    pub(super) fn charge(&mut self, count: usize, size: usize) -> Result<(), RbxError> {
        self.used = self.used.saturating_add(count.saturating_mul(size));
        return self.check(self.used);
    }

    /// Refuse a document too large to write as binary, which stores every
    /// property of a class for each of its instances, even if only one has
    /// it. Takes lists of a class's name, a number of its instances and the
    /// names of properties they have
    pub(super) fn check_columns<'a, N: IntoIterator<Item = &'a Name>>(
        &self,
        lists: impl Iterator<Item = (&'a Name, usize, N)>,
    ) -> Result<(), RbxError> {
        let mut classes: HashMap<&str, (usize, HashSet<&str>)> = HashMap::new();
        for (class_name, instances, names) in lists {
            let class = classes.entry(class_name.as_str()).or_default();
            class.0 += instances;
            class.1.extend(names.into_iter().map(Name::as_str));
        }
        let values = classes.values().fold(0_usize, |values, (count, names)| {
            values.saturating_add(count.saturating_mul(names.len()))
        });
        return self.check(values.saturating_mul(VALUE_SIZE));
    }

    fn check(&self, size: usize) -> Result<(), RbxError> {
        if size > self.limit {
            return Err(RbxError::Malformed(
                "the document would take too much memory".to_owned(),
            ));
        }
        return Ok(());
    }
}
